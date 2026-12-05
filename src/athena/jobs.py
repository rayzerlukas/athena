"""Job queue in Postgres (`jobs` table): the web process asks, the worker does (#87).

The web process only inserts jobs (`request_job`) and reads them (`latest_jobs`,
`get_job`); it never contacts ILIAS. The worker (`athena.worker`) claims the oldest
queued job with `SELECT … FOR UPDATE SKIP LOCKED`, runs one job at a time, never in
parallel with a scheduled crawl, and writes progress and the outcome to the job.

States: `queued` → `running` → `done` | `failed`. A job still `running` from before the
worker started (the worker died mid-job) is marked failed when the worker starts.
"""

import datetime as dt
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from athena.db.models import Event, Job, JobKind, JobState, Source

PROGRESS = {
    "download": "Download aus ILIAS",
    "index": "Dateien erfassen",
    "extract": "Text extrahieren",
    "deadlines": "Abgabetermine übernehmen",
    "login": "Anmeldung bei ILIAS",
}
"""Steps a running job reports in `jobs.progress`, with a label for the web app."""

STALE_ERROR = "Der Worker wurde während des Jobs beendet (Neustart oder Absturz)."


class JobError(ValueError):
    """An unknown job kind."""


async def request_job(session: AsyncSession, kind: JobKind | str) -> Job:
    """Queue a job of `kind` (`crawl`, `test_login`) for the worker and commit.

    If a job of that kind is already waiting, that one is returned instead of a second
    (a double click queues one crawl). Logs a `job_requested` event (source `web`).
    """
    try:
        kind = JobKind(kind)
    except ValueError as e:
        raise JobError(f"unknown job kind {kind!r}") from e
    for _ in range(3):
        # a partial unique index allows one queued job per kind, so two concurrent
        # requests can't both insert
        inserted = await session.scalar(
            insert(Job)
            .values(kind=kind, state=JobState.QUEUED)
            .on_conflict_do_nothing(index_elements=[Job.kind], index_where=Job.state == "queued")
            .returning(Job.id)
        )
        if inserted is not None:
            break
        await session.commit()
        waiting = await session.scalar(
            select(Job).where(Job.kind == kind, Job.state == JobState.QUEUED)
        )
        if waiting is not None:
            return waiting
        # the waiting job started in between: try to queue a new one
    else:
        raise JobError(f"could not queue a {kind.value} job")
    session.add(
        Event(
            source=Source.WEB,
            action="job_requested",
            entity="job",
            entity_id=str(inserted),
            data={"kind": kind.value},
        )
    )
    await session.commit()
    return await session.get_one(Job, inserted, populate_existing=True)


async def latest_jobs(
    session: AsyncSession, kind: JobKind | str | None = None, limit: int = 10
) -> list[Job]:
    """The newest jobs first, optionally of one kind."""
    query = select(Job).order_by(Job.id.desc()).limit(limit)
    if kind is not None:
        query = query.where(Job.kind == JobKind(kind))
    return list((await session.scalars(query)).all())


async def get_job(session: AsyncSession, job_id: int) -> Job | None:
    return await session.get(Job, job_id, populate_existing=True)


# --- worker side -------------------------------------------------------------------


async def claim_next(session: AsyncSession) -> Job | None:
    """Take the oldest queued job, mark it `running` and commit; None if there is none.

    `SKIP LOCKED`: a second worker (e.g. during a restart) never takes the same job.
    """
    job = await session.scalar(
        select(Job)
        .where(Job.state == JobState.QUEUED)
        .order_by(Job.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if job is None:
        await session.commit()  # end the transaction; a rollback would expire loaded jobs
        return None
    job.state = JobState.RUNNING
    job.started_at = dt.datetime.now(dt.UTC)
    await session.commit()
    return job


async def set_progress(session: AsyncSession, job_id: int, step: str) -> None:
    await session.execute(update(Job).where(Job.id == job_id).values(progress=step))
    await session.commit()


async def finish(
    session: AsyncSession,
    job_id: int,
    *,
    error: str | None = None,
    result: dict[str, Any] | None = None,
) -> None:
    """Mark a job `done`, or `failed` with `error` (plain words, no secrets)."""
    await session.execute(
        update(Job)
        .where(Job.id == job_id)
        .values(
            state=JobState.FAILED if error else JobState.DONE,
            finished_at=dt.datetime.now(dt.UTC),
            progress=None,
            result=result,
            error=error,
        )
    )
    await session.commit()


async def fail_stale(session: AsyncSession, started_before: dt.datetime) -> int:
    """Mark jobs left `running` by an earlier worker as failed; returns how many."""
    stale = await session.execute(
        update(Job)
        .where(Job.state == JobState.RUNNING, Job.started_at < started_before)
        .values(
            state=JobState.FAILED,
            finished_at=dt.datetime.now(dt.UTC),
            progress=None,
            error=STALE_ERROR,
        )
        .returning(Job.id)
    )
    ids = list(stale.scalars())
    await session.commit()
    return len(ids)
