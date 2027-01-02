"""The worker loop (`athena run`): scheduled crawls and jobs of the web app.

One loop, one thing at a time:

1. Re-read the live settings (`athena.live_config`): ILIAS credentials, crawl interval
   and videos flag, so changes from the web app apply without a restart.
2. Run the oldest queued job (`athena.jobs`), if there is one.
3. Otherwise crawl when the next scheduled crawl is due: right after the start, then
   `crawl_interval_minutes` after the end of the last crawl (scheduled or job).
4. Otherwise wait until the crawl is due, at most `POLL_SECONDS`, or until `stop`.

So a job never runs in parallel with a crawl, a new job starts within `POLL_SECONDS`, and
a changed interval applies to the next crawl. A `crawl` job counts as a crawl: it records
the usual `crawl` event (web app, crawl health, health check ping) and the next
scheduled crawl follows one interval after it.
"""

import asyncio
import contextlib
import datetime as dt
import signal
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from athena import health, jobs
from athena.common.logging import get_logger
from athena.config import Settings
from athena.crawl_job import CrawlResult, crawl_event_data, crawl_once, record_crawl
from athena.db.models import Job, JobKind
from athena.db.session import create_engine, create_sessionmaker
from athena.ilias.login import check_login
from athena.live_config import changed_fields

log = get_logger("athena.worker")

POLL_SECONDS = 5.0
"""How often an idle worker looks for new jobs."""

CRAWL_FAILED = "ILIAS rejected the login or could not be reached."
JOB_ERROR = "Internal error ({error})."

Reload = Callable[[Settings], Settings]


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


async def crawl(
    settings: Settings,
    job_id: int | None = None,
    sessions: async_sessionmaker[AsyncSession] | None = None,
) -> tuple[str, dict[str, Any], str | None]:
    """One crawl with its `crawl` event and, if it succeeded, the health check ping.

    Returns the status (`ok`, `failed`, `error`), the event data and the exception name
    if the crawl raised. With `job_id` (and `sessions`), progress goes to that job.
    """

    async def progress(step: str) -> None:
        if job_id is not None and sessions is not None:
            try:
                async with sessions() as session:
                    await jobs.set_progress(session, job_id, step)
            except Exception:
                log.exception("could not write job progress", job_id=job_id)

    started_at = _now()
    result: CrawlResult | None = None
    error = None
    try:
        result = await crawl_once(settings, progress=progress)
        status = result.status
    except Exception as e:
        log.exception("crawl failed, retrying next cycle")
        status, error = "error", type(e).__name__
    try:
        data = await record_crawl(settings, started_at, result, error, job_id=job_id)
    except Exception:
        log.exception("could not record the crawl")
        data = crawl_event_data(started_at, result, error, job_id)
    if status == "ok":
        await asyncio.to_thread(health.ping, settings.healthcheck_url)
    return status, data, error


@dataclass(frozen=True)
class Outcome:
    """What a finished job reports (`jobs.finish`)."""

    job_id: int
    error: str | None
    result: dict[str, Any] | None


class _Quiet:
    """Logs a failing database operation once, not on every poll, until it works again."""

    def __init__(self, what: str) -> None:
        self.what = what
        self.failing = False

    def failed(self, **context: Any) -> None:
        if not self.failing:
            log.exception(f"could not {self.what}, retrying quietly", **context)
        self.failing = True

    def ok(self) -> None:
        if self.failing:
            log.info(f"can {self.what} again")
        self.failing = False


async def run_job(
    settings: Settings, sessions: async_sessionmaker[AsyncSession], job: Job
) -> Outcome:
    """Run a claimed job; never raises (but for cancellation). Returns its outcome, which
    the caller stores (`store_outcome`)."""
    log.info("running job", job_id=job.id, kind=job.kind.value)
    error: str | None = None
    result: dict[str, Any] | None = None
    try:
        if job.kind == JobKind.CRAWL:
            status, result, crawl_error = await crawl(settings, job.id, sessions)
            if status == "failed":
                error = CRAWL_FAILED
            elif status != "ok":
                error = JOB_ERROR.format(error=crawl_error)
            elif result.get("download_ok") is None:  # ok, but nothing came from ILIAS
                result["note"] = "no_modules" if settings.ilias_configured else "no_credentials"
        elif job.kind == JobKind.INDEX:
            # no `crawl` event: nothing came from ILIAS, so this must not count as a sync
            async def progress(step: str) -> None:
                async with sessions() as session:
                    await jobs.set_progress(session, job.id, step)

            indexed = await crawl_once(settings, download=False, progress=progress)
            result = {
                "added_count": len(indexed.index.added),
                "extracted_count": len(indexed.extract.extracted),
            }
        else:  # JobKind.TEST_LOGIN
            async with sessions() as session:
                await jobs.set_progress(session, job.id, "login")
            login = await check_login(settings)
            result = {"ok": login.ok, "message": login.message}
            error = None if login.ok else login.message
    except Exception as e:
        log.exception("job failed", job_id=job.id)
        error = JOB_ERROR.format(error=type(e).__name__)
    log.info("job finished", job_id=job.id, kind=job.kind.value, ok=error is None)
    return Outcome(job.id, error, result)


async def store_outcome(sessions: async_sessionmaker[AsyncSession], outcome: Outcome) -> None:
    async with sessions() as session:
        await jobs.finish(session, outcome.job_id, error=outcome.error, result=outcome.result)


async def _claim(sessions: async_sessionmaker[AsyncSession], quiet: _Quiet) -> Job | None:
    try:
        async with sessions() as session:
            job = await jobs.claim_next(session)
    except Exception:
        quiet.failed()
        return None
    quiet.ok()
    return job


class _Refresh:
    """Re-read the live settings before each step; a failure keeps the previous ones and
    is logged once (not every poll), by exception name only: a validation message would
    quote the offending value."""

    def __init__(self, reload: Reload | None) -> None:
        self.reload = reload
        self.failing = False

    def __call__(self, settings: Settings) -> Settings:
        if self.reload is None:
            return settings
        try:
            fresh = self.reload(settings)
        except Exception as e:
            if not self.failing:
                log.error(
                    "could not re-read the settings, keeping the previous ones",
                    error=type(e).__name__,
                )
            self.failing = True
            return settings
        self.failing = False
        if changed := changed_fields(settings, fresh):
            log.info("settings changed", fields=changed)  # names only, never values
        return fresh


async def run(
    settings: Settings,
    stop: asyncio.Event | None = None,
    reload: Reload | None = None,
    poll_seconds: float = POLL_SECONDS,
) -> None:
    """Run until stopped (SIGTERM/SIGINT, or `stop` from tests). `reload` re-reads the
    live settings before each step (`live_config.reload`; None: keep `settings`)."""
    if stop is None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(NotImplementedError):  # not available on Windows
                loop.add_signal_handler(sig, stop.set)

    started_at = _now()
    # what the heartbeat reports (web app, health checks)
    state: dict[str, str | int | None] = {
        "started_at": started_at.isoformat(),
        "state": "idle",
        "next_crawl_at": None,
        "job_id": None,
        # the web process judges crawl health with the interval the worker uses now
        "crawl_interval_minutes": settings.crawl_interval_minutes,
    }
    changed = asyncio.Event()

    def set_state(**values: str | int | None) -> None:
        state.update(values)
        changed.set()  # beat now: the web app shows crawls and jobs at once

    engine = create_engine(settings.database_url)
    sessions = create_sessionmaker(engine)
    try:
        async with sessions() as session:
            if stale := await jobs.fail_stale(session, started_at):
                log.warning("jobs of a previous worker marked as failed", count=stale)
    except Exception:
        log.exception("could not check for jobs left by a previous worker")
    beating = asyncio.create_task(
        health.heartbeat_loop(sessions, "worker", lambda: dict(state), stop, wake=changed)
    )
    refresh = _Refresh(reload)
    polling = _Quiet("look for jobs")
    storing = _Quiet("store a job's outcome")
    unstored: list[Outcome] = []
    """Outcomes not yet in the database (it was down): retried before the next job, so
    no job stays `running`."""
    last_crawl_end: dt.datetime | None = None
    enabled: bool | None = None
    try:
        while not stop.is_set():
            settings = refresh(settings)
            if state["crawl_interval_minutes"] != settings.crawl_interval_minutes:
                set_state(crawl_interval_minutes=settings.crawl_interval_minutes)
            for outcome in list(unstored):
                try:
                    await store_outcome(sessions, outcome)
                except Exception:
                    storing.failed(job_id=outcome.job_id)
                    break
                storing.ok()
                unstored.remove(outcome)
            interval = dt.timedelta(minutes=max(settings.crawl_interval_minutes, 0))
            if enabled is not (interval > dt.timedelta(0)):
                enabled = interval > dt.timedelta(0)
                if not enabled:
                    log.info("crawling disabled (crawl_interval_minutes=0), waiting for jobs")

            job = await _claim(sessions, polling) if not unstored else None
            if job is not None:
                if job.kind == JobKind.CRAWL:
                    set_state(state="crawling", next_crawl_at=None, job_id=job.id)
                else:  # the scheduled crawl stays as planned
                    set_state(state=job.kind.value, job_id=job.id)
                unstored.append(await run_job(settings, sessions, job))
                if job.kind == JobKind.CRAWL:
                    last_crawl_end = _now()
                set_state(state="idle", job_id=None)
                continue

            now = _now()
            due = None
            if enabled:
                due = now if last_crawl_end is None else last_crawl_end + interval
            if due is not None and due <= now:
                set_state(state="crawling", next_crawl_at=None)
                await crawl(settings)
                last_crawl_end = _now()
                set_state(state="idle")
                continue

            if state["next_crawl_at"] != (next_at := due.isoformat() if due else None):
                set_state(next_crawl_at=next_at)
            timeout = poll_seconds
            if due is not None:
                timeout = min(timeout, (due - now).total_seconds())
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=timeout)
    finally:
        stop.set()
        for outcome in unstored:  # last try; else the next start fails the job as stale
            with contextlib.suppress(Exception):
                await store_outcome(sessions, outcome)
        await beating
        await engine.dispose()
    log.info("worker stopped")
