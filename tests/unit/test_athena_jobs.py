"""`athena.jobs`: the job queue in Postgres (#87)."""

import asyncio
import datetime as dt

import pytest
from sqlalchemy import select

from athena import jobs
from athena.db.models import Event, Job, JobKind, JobState, Source


async def test_request_job_queues_once_and_logs(session):
    crawl = await jobs.request_job(session, "crawl")
    assert (crawl.kind, crawl.state) == (JobKind.CRAWL, JobState.QUEUED)
    assert crawl.requested_at is not None
    again = await jobs.request_job(session, JobKind.CRAWL)  # double click: same job
    assert again.id == crawl.id
    login = await jobs.request_job(session, "test_login")
    assert login.id != crawl.id

    events = (await session.scalars(select(Event).order_by(Event.id))).all()
    assert [(e.source, e.action, e.entity_id, e.data) for e in events] == [
        (Source.WEB, "job_requested", str(crawl.id), {"kind": "crawl"}),
        (Source.WEB, "job_requested", str(login.id), {"kind": "test_login"}),
    ]
    with pytest.raises(jobs.JobError, match="unknown job kind"):
        await jobs.request_job(session, "rm -rf")


async def test_lifecycle(session):
    job = await jobs.request_job(session, "crawl")
    claimed = await jobs.claim_next(session)
    assert claimed is not None and claimed.id == job.id
    assert claimed.state == JobState.RUNNING and claimed.started_at is not None
    assert await jobs.claim_next(session) is None  # nothing queued any more

    await jobs.set_progress(session, job.id, "download")
    assert (await jobs.get_job(session, job.id)).progress == "download"
    # a new crawl can be queued while one runs
    assert (await jobs.request_job(session, "crawl")).id != job.id

    await jobs.finish(session, job.id, result={"status": "ok"})
    done = await jobs.get_job(session, job.id)
    assert (done.state, done.result, done.error, done.progress) == (
        JobState.DONE,
        {"status": "ok"},
        None,
        None,
    )
    assert done.finished_at is not None


async def test_failed_job(session):
    job = await jobs.request_job(session, "test_login")
    await jobs.claim_next(session)
    await jobs.finish(session, job.id, error="ILIAS hat die Anmeldung abgelehnt")
    failed = await jobs.get_job(session, job.id)
    assert (failed.state, failed.error) == (JobState.FAILED, "ILIAS hat die Anmeldung abgelehnt")


async def test_claim_takes_the_oldest_and_skips_locked_jobs(sessions):
    async with sessions() as session:
        first = await jobs.request_job(session, "crawl")
        second = await jobs.request_job(session, "test_login")

    async with sessions() as holder, sessions() as other:
        # an uncommitted claim in one transaction holds the row lock on the oldest job
        locked = await holder.scalar(
            select(Job).where(Job.id == first.id).with_for_update(skip_locked=True)
        )
        assert locked is not None
        claimed = await asyncio.wait_for(jobs.claim_next(other), 5)  # no waiting on the lock
        assert claimed is not None and claimed.id == second.id
        await holder.rollback()

    async with sessions() as session:
        claimed = await jobs.claim_next(session)
        assert claimed is not None and claimed.id == first.id


async def test_latest_jobs(session):
    ids = [(await jobs.request_job(session, kind)).id for kind in ("crawl", "test_login")]
    await jobs.claim_next(session)
    third = await jobs.request_job(session, "crawl")
    assert [j.id for j in await jobs.latest_jobs(session)] == [third.id, *reversed(ids)]
    assert [j.id for j in await jobs.latest_jobs(session, "crawl")] == [third.id, ids[0]]
    assert [j.id for j in await jobs.latest_jobs(session, limit=1)] == [third.id]
    assert await jobs.get_job(session, 999) is None


async def test_fail_stale(session):
    old = await jobs.request_job(session, "crawl")
    await jobs.claim_next(session)
    worker_start = dt.datetime.now(dt.UTC)
    queued = await jobs.request_job(session, "test_login")

    assert await jobs.fail_stale(session, worker_start) == 1
    stale = await jobs.get_job(session, old.id)
    assert (stale.state, stale.error) == (JobState.FAILED, jobs.STALE_ERROR)
    assert stale.finished_at is not None
    assert (await jobs.get_job(session, queued.id)).state == JobState.QUEUED  # still to do
    assert await jobs.fail_stale(session, worker_start) == 0


async def test_concurrent_requests_queue_one_job(sessions):
    """Two web requests at the same moment: the partial unique index lets one insert,
    the other gets the same job (review of #91)."""

    async def request() -> int:
        async with sessions() as session:
            return (await jobs.request_job(session, "crawl")).id

    ids = await asyncio.gather(*(request() for _ in range(8)))
    assert len(set(ids)) == 1
    async with sessions() as session:
        queued = (await session.scalars(select(Job).where(Job.state == JobState.QUEUED))).all()
        requested = (await session.scalars(select(Event))).all()
    assert len(queued) == 1 and len(requested) == 1
