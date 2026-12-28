"""Heartbeats of the long-running processes and the checks built on them.

The worker writes a heartbeat (`heartbeats` table) every `HEARTBEAT_SECONDS`, the backup
script after each run.
- `athena health worker` exits non-zero when the heartbeat is older than `STALE_AFTER`;
  Compose uses it as the container health check. A worker whose event loop hangs stops
  beating and turns unhealthy, even though its container still runs.
- `problem` and `backup_problem` say what is wrong (worker down, no crawl for two
  intervals, backups failing or missing) for the web app.
- `crawl_health` tells the connector how fresh the crawled data is, from the `crawl`
  events and the worker heartbeat.
"""

import asyncio
import datetime as dt
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from athena.common.logging import get_logger
from athena.db.models import Event, Heartbeat

log = get_logger("athena.health")

HEARTBEAT_SECONDS = 60
STALE_AFTER = dt.timedelta(minutes=5)
"""A heartbeat older than this means the process hangs or is gone."""

WORKER_DOWN = "No sign of life for {age}. Nothing is synced."
WORKER_NEVER_SEEN = "No sign of life yet. Nothing is synced."
NO_CRAWL = "No sync has finished for {age} (interval {interval})."
BACKUP_FAILED = "The database backup failed ({error})."
BACKUP_MISSING = "The last good database backup is {age} old."

BACKUP_MAX_AGE = dt.timedelta(hours=26)
"""Backups run daily; older than this means at least one was missed."""


@dataclass(frozen=True)
class Beat:
    at: dt.datetime
    data: dict[str, Any]

    def age(self, now: dt.datetime) -> dt.timedelta:
        return now - self.at

    def alive(self, now: dt.datetime) -> bool:
        return self.age(now) <= STALE_AFTER


async def beat(
    session: AsyncSession,
    component: str,
    data: dict[str, Any] | None = None,
    now: dt.datetime | None = None,
) -> None:
    """Record a sign of life of `component` (insert or update its row) and commit."""
    at = now or dt.datetime.now(dt.UTC)
    stmt = insert(Heartbeat).values(component=component, at=at, data=data or {})
    stmt = stmt.on_conflict_do_update(
        index_elements=[Heartbeat.component], set_={"at": at, "data": data or {}}
    )
    await session.execute(stmt)
    await session.commit()


async def heartbeats(session: AsyncSession) -> dict[str, Beat]:
    rows = (await session.scalars(select(Heartbeat))).all()
    return {r.component: Beat(r.at, r.data or {}) for r in rows}


async def last_crawl_at(session: AsyncSession) -> dt.datetime | None:
    """When the worker last finished a crawl (its `crawl` event), whatever the result."""
    return await session.scalar(
        select(Event.created_at).where(Event.action == "crawl").order_by(Event.id.desc()).limit(1)
    )


@dataclass(frozen=True)
class CrawlRecord:
    """A finished worker crawl (its `crawl` event, see `crawl_job.record_crawl`)."""

    at: dt.datetime
    status: str
    """`ok`, `failed` (ILIAS download failed) or `error` (the crawl raised)."""
    error: str | None = None
    """For `error`: the exception's class name, never its message."""
    downloaded: bool = True
    """False when nothing was downloaded: no ILIAS login or no modules (or it failed)."""


async def last_crawls(session: AsyncSession) -> tuple[CrawlRecord | None, dt.datetime | None]:
    """The last finished crawl, whatever its result, and when the last successful one ended."""
    last = await session.scalar(
        select(Event).where(Event.action == "crawl").order_by(Event.id.desc()).limit(1)
    )
    success_at = await session.scalar(
        select(Event.created_at)
        .where(Event.action == "crawl", Event.data["status"].as_string() == "ok")
        .order_by(Event.id.desc())
        .limit(1)
    )
    record = None
    if last is not None:
        data = last.data or {}
        error = data.get("error")
        record = CrawlRecord(
            last.created_at,
            str(data.get("status") or "?"),
            str(error) if error else None,
            downloaded=data.get("download_ok") is True,
        )
    return record, success_at


async def last_download_at(session: AsyncSession) -> dt.datetime | None:
    """When a crawl last downloaded from ILIAS. A crawl without a login or modules is
    `ok` too, but only indexes files that are already there."""
    return await session.scalar(
        select(Event.created_at)
        .where(Event.action == "crawl", Event.data["download_ok"].as_boolean().is_(True))
        .order_by(Event.id.desc())
        .limit(1)
    )


WORKER_NOT_RUNNING = "worker not running, nothing is being crawled"
DOWNLOAD_FAILED = "ILIAS download failed (e.g. login failed or ILIAS unreachable)"
CRAWL_ERROR = "crawl failed with an internal error ({error})"
MAX_ERROR_CHARS = 80
"""`error` is an exception class name; the cap keeps `last_error` short whatever it holds."""


@dataclass(frozen=True)
class CrawlHealth:
    """How fresh the crawled data is, for the connector (in English, Claude reads it)."""

    enabled: bool
    """False with `crawl_interval_minutes` 0: nothing is crawled, so nothing is stale."""
    last_success_at: dt.datetime | None
    last_error: str | None
    stale: bool


def worker_interval(worker: Beat | None, fallback: int) -> int:
    """The crawl interval the worker uses now (its heartbeat; the web app can change it
    live), else `fallback` (the web process's own setting, e.g. an older worker)."""
    value = worker.data.get("crawl_interval_minutes") if worker else None
    return value if isinstance(value, int) and not isinstance(value, bool) else fallback


def crawl_health(
    now: dt.datetime,
    worker: Beat | None,
    last: CrawlRecord | None,
    last_success_at: dt.datetime | None,
    crawl_interval_minutes: int,
) -> CrawlHealth:
    """Stale when crawling is enabled and the worker is down (see `problem`), the last
    crawl failed, or no crawl succeeded within two intervals (or ever).

    The interval is the wait after a crawl finishes, so a long, healthy crawl pushes the
    next success past two intervals: while the worker is crawling, a success within three
    intervals still counts as fresh. With crawling disabled the data is deliberately not
    refreshed; it is never stale. The worker's heartbeat interval wins over
    `crawl_interval_minutes` (`worker_interval`).
    """
    crawl_interval_minutes = worker_interval(worker, crawl_interval_minutes)
    if crawl_interval_minutes <= 0:
        return CrawlHealth(False, last_success_at, None, stale=False)
    error = None
    found = problem(now, worker, last.at if last else None, crawl_interval_minutes)
    if found is not None and found.kind == "worker_down":
        error = WORKER_NOT_RUNNING
    elif last is not None and last.status == "failed":
        error = DOWNLOAD_FAILED
    elif last is not None and last.status != "ok":
        error = CRAWL_ERROR.format(error=(last.error or "unknown")[:MAX_ERROR_CHARS])
    crawling = worker is not None and worker.data.get("state") == "crawling"
    max_age = dt.timedelta(minutes=(3 if crawling else 2) * crawl_interval_minutes)
    too_old = last_success_at is None or now - last_success_at > max_age
    return CrawlHealth(True, last_success_at, error, stale=error is not None or too_old)


async def load_crawl_health(
    session: AsyncSession, now: dt.datetime, crawl_interval_minutes: int
) -> CrawlHealth:
    worker = (await heartbeats(session)).get("worker")
    last, success_at = await last_crawls(session)
    return crawl_health(now, worker, last, success_at, crawl_interval_minutes)


def fmt_age(age: dt.timedelta) -> str:
    minutes = int(age.total_seconds() // 60)
    if minutes < 1:
        return f"{max(int(age.total_seconds()), 0)} s"
    if minutes < 120:
        return f"{minutes} min"
    if minutes < 48 * 60:
        return f"{minutes // 60} h"
    return f"{minutes // (24 * 60)} days"


@dataclass(frozen=True)
class Problem:
    kind: str
    """`worker_down`, `no_crawl`, `backup_failed` or `backup_missing`."""
    text: str


def problem(
    now: dt.datetime,
    worker: Beat | None,
    last_crawl: dt.datetime | None,
    crawl_interval_minutes: int,
) -> Problem | None:
    """What is wrong with the worker, or None if it is fine.

    - no heartbeat for longer than `STALE_AFTER` (or none at all): the worker is down;
    - crawling enabled and no crawl finished for two intervals since the later of the
      worker's start and the last crawl: crawls hang or never finish.
    """
    if worker is None or not worker.alive(now):
        text = WORKER_DOWN.format(age=fmt_age(worker.age(now))) if worker else WORKER_NEVER_SEEN
        return Problem("worker_down", text)
    crawl_interval_minutes = worker_interval(worker, crawl_interval_minutes)
    if crawl_interval_minutes <= 0:
        return None
    candidates = [t for t in (last_crawl, parse_time(worker.data.get("started_at"))) if t]
    if not candidates:
        return None
    since = max(candidates)
    if now - since > dt.timedelta(minutes=2 * crawl_interval_minutes):
        interval = fmt_age(dt.timedelta(minutes=crawl_interval_minutes))
        return Problem("no_crawl", NO_CRAWL.format(age=fmt_age(now - since), interval=interval))
    return None


def backup_problem(now: dt.datetime, backup: Beat | None) -> Problem | None:
    """What is wrong with the database backups (see backup/backup.sh), or None.

    Without any backup record the backup service is not deployed (e.g. development);
    that is not reported.
    """
    if backup is None:
        return None
    if backup.data.get("ok") is False:
        error = str(backup.data.get("error") or "unknown error")[:200]
        return Problem("backup_failed", BACKUP_FAILED.format(error=error))
    last = parse_time(backup.data.get("last_success")) or backup.at
    if now - last > BACKUP_MAX_AGE:
        return Problem("backup_missing", BACKUP_MISSING.format(age=fmt_age(now - last)))
    return None


def parse_time(value: object) -> dt.datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return dt.datetime.fromisoformat(value)
    except ValueError:
        return None


async def heartbeat_loop(
    sessions: async_sessionmaker[AsyncSession],
    component: str,
    data: Callable[[], dict[str, Any]],
    stop: asyncio.Event,
    every: float = HEARTBEAT_SECONDS,
    wake: asyncio.Event | None = None,
) -> None:
    """Beat every `every` seconds until `stop` is set, and right away when `wake` is set
    (the state changed). Database errors are logged, not raised: a short database outage
    must not kill the process."""
    wake = wake or asyncio.Event()
    while not stop.is_set():
        wake.clear()
        try:
            async with sessions() as session:
                await beat(session, component, data())
        except Exception:
            log.exception("could not write heartbeat", component=component)
        waiting = [asyncio.create_task(stop.wait()), asyncio.create_task(wake.wait())]
        await asyncio.wait(waiting, timeout=every, return_when=asyncio.FIRST_COMPLETED)
        for task in waiting:
            task.cancel()
        await asyncio.gather(*waiting, return_exceptions=True)


async def check(sessions: async_sessionmaker[AsyncSession], component: str) -> bool:
    """True if `component` beat within `STALE_AFTER` (for `athena health`)."""
    async with sessions() as session:
        beats = await heartbeats(session)
    found = beats.get(component)
    return found is not None and found.alive(dt.datetime.now(dt.UTC))


def ping(url: str | None) -> None:
    """GET `url` (e.g. healthchecks.io) after a successful cycle. Never raises."""
    if not url:
        return
    try:
        with urllib.request.urlopen(url, timeout=10) as response:
            response.read()
    except Exception as e:
        log.warning("healthcheck ping failed", error=repr(e))
