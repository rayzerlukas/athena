"""What the web app says about syncing (a crawl, in the user's words): the last crawl, a
running job, and what else is wrong (worker, stale data, backup)."""

import datetime as dt
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from athena import jobs
from athena.db.models import Job, JobKind, JobState, Module
from athena.health import (
    Beat,
    CrawlRecord,
    backup_problem,
    crawl_health,
    heartbeats,
    last_crawls,
    last_download_at,
    problem,
)
from athena.timefmt import fmt_past

RECENT_JOB = dt.timedelta(hours=1)
"""A finished job is shown this long after it ended."""
STUCK_AFTER = dt.timedelta(minutes=10)
"""A job still queued after this long although no worker is alive: the page stops polling
and says so. (With a live worker it waits for a long crawl.)"""
POLL_SECONDS = 2
STUCK = "The worker does not respond. This starts once it runs again."
STOPPED = "The worker does not respond."
WAITING = "waiting for the worker"
DOWNLOAD_FAILED = "ILIAS rejected the login or could not be reached."

NOTES = {
    "no_credentials": "Nothing was downloaded: there is no ILIAS login.",
    "no_modules": "Nothing was downloaded: there are no modules.",
}


@dataclass(frozen=True)
class JobView:
    id: int
    active: bool
    """Queued or running: the button that requests this job is disabled."""
    state: str
    """CSS class: `ok`, `warn`, `muted`."""
    title: str
    text: str = ""
    note: str = ""
    poll: bool = False
    """The page refreshes the line while the job waits (not too long) or runs."""


TITLES = {
    JobKind.CRAWL: ("Sync requested", "Syncing", "Sync finished", "Sync failed"),
    JobKind.INDEX: ("Waiting to be read", "Reading files", "Files read", "Reading failed"),
    JobKind.TEST_LOGIN: ("Login test requested", "Testing", "Login works", "Login failed"),
}
"""Per job kind: queued, running, done, failed."""


def job_view(job: Job, worker: Beat | None, now: dt.datetime) -> JobView:
    alive = worker is not None and worker.alive(now)
    queued, running, done, failed = TITLES[job.kind]
    if job.state == JobState.QUEUED:
        if not alive and now - job.requested_at > STUCK_AFTER:
            return JobView(job.id, True, "warn", queued, STUCK)
        return JobView(job.id, True, "muted", queued, WAITING, poll=True)
    if job.state == JobState.RUNNING:
        if not alive:
            return JobView(job.id, True, "warn", running, STOPPED)
        step = jobs.PROGRESS.get(job.progress or "", "starting")
        return JobView(job.id, True, "muted", running, step, poll=True)
    if job.state == JobState.FAILED:
        return JobView(job.id, False, "warn", failed, job.error or "")
    note = NOTES.get(str((job.result or {}).get("note") or ""), "")
    return JobView(job.id, False, "ok", done, note=note)


def shown_job(job: Job | None, now: dt.datetime) -> bool:
    """Queued and running jobs, and finished ones for `RECENT_JOB`."""
    if job is None:
        return False
    if job.state in (JobState.QUEUED, JobState.RUNNING):
        return True
    return job.finished_at is not None and now - job.finished_at <= RECENT_JOB


@dataclass(frozen=True)
class Sync:
    """The state of syncing, for the overview and the header of the other pages."""

    state: str
    """`run`, `bad`, `ok` or `none` (never synced)."""
    text: str
    """On the overview, e.g. `Last sync 09:12, OK`."""
    short: str
    """In the header, e.g. `Synced 09:12`."""
    note: str = ""
    job: JobView | None = None
    """An active job, whose line the overview polls."""
    poll: bool = False
    """A scheduled crawl runs (no job): the overview polls `/sync`."""
    check_login: bool = False
    """The download failed: the ILIAS login may be wrong."""


def sync_state(
    now: dt.datetime,
    tz: ZoneInfo,
    job: Job | None,
    worker: Beat | None,
    last: CrawlRecord | None,
    synced_at: dt.datetime | None,
) -> Sync:
    """`synced_at`: when a crawl last downloaded from ILIAS (`last_download_at`)."""
    recent = job if job is not None and shown_job(job, now) else None
    if recent is not None:
        view = job_view(recent, worker, now)
        if view.active:
            state = "run" if view.poll else "bad"
            short = view.title if view.poll else "Worker not running"
            return Sync(state, f"{view.title}: {view.text}", short, job=view)
        # a job that failed without a crawl of its own (the worker stopped meanwhile)
        ended = recent.finished_at
        if view.state == "warn" and ended and (last is None or ended > last.at):
            login = last is not None and last.status == "failed"
            data_from = _data_from(synced_at, now, tz)
            text = f"{view.title}: {view.text}"
            return Sync("bad", text, view.title, data_from, check_login=login)
    if worker is not None and worker.alive(now) and worker.data.get("state") == "crawling":
        return Sync("run", "Syncing", "Syncing", poll=True)
    if last is None:
        return Sync("none", "Not synced yet", "Not synced yet")
    if last.status == "ok":
        note = job_view(recent, worker, now).note if recent is not None else ""
        # nothing downloaded (no login or no modules): not a sync for the user
        at = last.at if last.downloaded else synced_at
        if at is None:
            return Sync("none", "Not synced yet", "Not synced yet", note)
        at = fmt_past(at, now, tz)
        return Sync("ok", f"Last sync {at}, OK", f"Synced {at}", note)
    at = fmt_past(last.at, now, tz)
    data_from = _data_from(synced_at, now, tz)
    if last.status == "failed":
        text = f"Sync failed ({at}): {DOWNLOAD_FAILED}"
        return Sync("bad", text, "Sync failed", data_from, check_login=True)
    text = f"Sync failed ({at}): internal error ({last.error or 'unknown'})."
    return Sync("bad", text, "Sync failed", data_from)


def _data_from(synced_at: dt.datetime | None, now: dt.datetime, tz: ZoneInfo) -> str:
    return f"Last good sync: {fmt_past(synced_at, now, tz)}" if synced_at else ""


async def load_sync(session: AsyncSession, now: dt.datetime, tz: ZoneInfo) -> Sync | None:
    """The state of syncing, or None without modules (there is nothing to sync)."""
    if not await session.scalar(select(func.count(Module.key))):
        return None
    job = next(iter(await jobs.latest_jobs(session, JobKind.CRAWL, limit=1)), None)
    worker = (await heartbeats(session)).get("worker")
    last, _ = await last_crawls(session)
    return sync_state(now, tz, job, worker, last, await last_download_at(session))


@dataclass(frozen=True)
class Alert:
    title: str
    text: str


def alerts(
    now: dt.datetime,
    tz: ZoneInfo,
    beats: dict[str, Beat],
    last: CrawlRecord | None,
    success_at: dt.datetime | None,
    interval: int,
) -> list[Alert]:
    """What needs attention besides a failed sync (`sync_state` says that): worker down or
    hanging, data stale, backups failing."""
    found: list[Alert] = []
    worker = beats.get("worker")
    trouble = problem(now, worker, last.at if last else None, interval)
    if trouble is not None:
        title = "Worker not running" if trouble.kind == "worker_down" else "Sync stuck"
        found.append(Alert(title, trouble.text))
    elif (
        last is not None
        and last.status == "ok"
        and success_at is not None
        and crawl_health(now, worker, last, success_at, interval).stale
    ):
        text = f"The last good sync was {fmt_past(success_at, now, tz)}."
        found.append(Alert("Data out of date", text))
    if (backup := backup_problem(now, beats.get("backup"))) is not None:
        found.append(Alert("Backup", backup.text))
    return found
