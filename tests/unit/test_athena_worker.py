"""The worker loop with jobs of the web app (#87): crawl and test_login jobs, waking up
early, stale jobs, live settings. ILIAS is a fake; crawls are faked."""

import asyncio
import datetime as dt
from collections.abc import Awaitable, Callable

import pytest
from fake_ilias import FakeIlias
from pydantic import SecretStr
from sqlalchemy import select

from athena import health, jobs, worker
from athena.config import Settings
from athena.crawl_job import CrawlResult
from athena.db.models import Event, JobState
from athena.ilias.login import LoginResult
from athena.indexer import IndexReport

POLL = 0.05


@pytest.fixture
def settings(migrated_db, tmp_path) -> Settings:
    return Settings(  # pyright: ignore[reportCallIssue]
        _env_file=None,
        database_url=migrated_db,
        crawl_interval_minutes=180,
        healthcheck_url="http://example.invalid/ping",
        data_dir=tmp_path,
    )


@pytest.fixture
def pinged(monkeypatch) -> list:
    calls: list = []
    monkeypatch.setattr(health, "ping", calls.append)
    return calls


async def until(check: Callable[[], Awaitable[bool]], timeout: float = 10) -> None:
    """Poll `check` until it is true (no fixed sleeps: CI is slow)."""
    deadline = asyncio.get_running_loop().time() + timeout
    while not await check():
        assert asyncio.get_running_loop().time() < deadline, "condition not met in time"
        await asyncio.sleep(0.02)


async def idle_beat(sessions) -> health.Beat:
    """The first heartbeat of an idle worker that knows its next crawl (the heartbeat is
    written by its own task, a moment after the state changed)."""
    found: dict[str, health.Beat] = {}

    async def idle() -> bool:
        async with sessions() as session:
            beat = (await health.heartbeats(session)).get("worker")
        if beat is None or beat.data["state"] != "idle" or not beat.data["next_crawl_at"]:
            return False
        found["beat"] = beat
        return True

    await until(idle)
    return found["beat"]


def job_state(sessions, job_id: int, *states: JobState) -> Callable[[], Awaitable[bool]]:
    async def check() -> bool:
        async with sessions() as session:
            job = await jobs.get_job(session, job_id)
        return job is not None and job.state in states

    return check


def start(settings: Settings, **kwargs) -> tuple[asyncio.Event, asyncio.Task]:
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(settings, stop, poll_seconds=POLL, **kwargs))
    return stop, task


async def finish(stop: asyncio.Event, task: asyncio.Task) -> None:
    stop.set()
    await asyncio.wait_for(task, 10)  # honours stop while idle


async def test_crawl_job_counts_as_a_crawl(sessions, settings, pinged, monkeypatch):
    crawls: list[str] = []
    progress_seen: list[str | None] = []

    async def fake_crawl(_settings, progress):
        crawls.append("crawl")
        await progress("download")
        async with sessions() as session:
            progress_seen.append((await jobs.latest_jobs(session))[0].progress)
        return CrawlResult(index=IndexReport(added=["os/a.pdf"]), download_ok=True)

    monkeypatch.setattr(worker, "crawl_once", fake_crawl)
    async with sessions() as session:
        job = await jobs.request_job(session, "crawl")  # waiting before the worker starts

    stop, task = start(settings)
    await until(job_state(sessions, job.id, JobState.DONE))
    beat = await idle_beat(sessions)
    await finish(stop, task)

    # the job replaced the crawl at start; the next one follows one interval later
    assert crawls == ["crawl"]
    assert progress_seen == ["download"]
    assert pinged == ["http://example.invalid/ping"]
    async with sessions() as session:
        done = await jobs.get_job(session, job.id)
        (event,) = (await session.scalars(select(Event).where(Event.action == "crawl"))).all()
    assert done.result["status"] == "ok" and done.result["added"] == ["os/a.pdf"]
    assert event.data["job_id"] == job.id and event.data["added_count"] == 1
    next_at = dt.datetime.fromisoformat(beat.data["next_crawl_at"])
    assert next_at - done.finished_at == pytest.approx(
        dt.timedelta(minutes=180), abs=dt.timedelta(minutes=1)
    )
    assert beat.data["crawl_interval_minutes"] == 180
    assert "note" not in done.result  # files came from ILIAS


@pytest.mark.parametrize(("username", "note"), [(None, "no_credentials"), ("uabcd", "no_modules")])
async def test_crawl_job_without_download_has_a_note(
    sessions, settings, pinged, monkeypatch, username, note
):
    """`done`, but nothing came from ILIAS: the result says why (for the web app)."""

    async def fake_crawl(_settings, progress):
        return CrawlResult(index=IndexReport(), download_ok=None)

    monkeypatch.setattr(worker, "crawl_once", fake_crawl)
    async with sessions() as session:
        job = await jobs.request_job(session, "crawl")
    live = settings.model_copy(
        update={"ilias_username": username, "ilias_password": SecretStr("pw")}
    )
    stop, task = start(live)
    await until(job_state(sessions, job.id, JobState.DONE))
    await finish(stop, task)
    async with sessions() as session:
        assert (await jobs.get_job(session, job.id)).result["note"] == note


async def test_outcome_is_stored_when_the_database_is_back(sessions, settings, pinged, monkeypatch):
    """`jobs.finish` fails (database blip): the job must not stay `running`. The worker
    retries, logs once, and runs no new job before the outcome is stored."""
    calls: list[int] = []
    real_finish = jobs.finish
    logged: list[str] = []

    async def flaky_finish(session, job_id, **kwargs):
        calls.append(job_id)
        if len(calls) < 4:
            raise ConnectionError("database down")
        await real_finish(session, job_id, **kwargs)

    async def fake_login(_settings):
        return LoginResult(True, "ok")

    monkeypatch.setattr(jobs, "finish", flaky_finish)
    monkeypatch.setattr(worker, "check_login", fake_login)
    monkeypatch.setattr(worker.log, "exception", lambda msg, **_kw: logged.append(msg))
    async with sessions() as session:
        first = await jobs.request_job(session, "test_login")
    stop, task = start(settings.model_copy(update={"crawl_interval_minutes": 0}))
    await until(job_state(sessions, first.id, JobState.DONE))
    await finish(stop, task)
    assert calls == [first.id] * 4
    assert logged == ["could not store a job's outcome, retrying quietly"]


async def test_outcome_is_stored_on_stop(sessions, settings, monkeypatch):
    """Stopped right after a job whose outcome could not be stored: one last try."""
    calls: list[int] = []
    real_finish = jobs.finish
    stop = asyncio.Event()

    async def finish_after_stop(session, job_id, **kwargs):
        calls.append(job_id)
        if not stop.is_set():
            stop.set()
            raise ConnectionError("database down")
        await real_finish(session, job_id, **kwargs)

    async def fake_login(_settings):
        return LoginResult(True, "ok")

    monkeypatch.setattr(jobs, "finish", finish_after_stop)
    monkeypatch.setattr(worker, "check_login", fake_login)
    async with sessions() as session:
        job = await jobs.request_job(session, "test_login")
    live = settings.model_copy(update={"crawl_interval_minutes": 0})
    await asyncio.wait_for(worker.run(live, stop, poll_seconds=POLL), 10)
    async with sessions() as session:
        assert (await jobs.get_job(session, job.id)).state == JobState.DONE


async def test_worker_wakes_up_for_a_job(sessions, settings, pinged, monkeypatch):
    """A job requested while the worker waits for the next crawl runs within the poll
    interval; a test_login job never crawls."""
    crawls: list[str] = []
    logins: list[Settings] = []

    async def fake_crawl(_settings, progress):
        crawls.append("crawl")
        return CrawlResult(index=IndexReport(), download_ok=None)

    async def fake_login(s):
        logins.append(s)
        return LoginResult(False, "ILIAS hat die Anmeldung abgelehnt.")

    monkeypatch.setattr(worker, "crawl_once", fake_crawl)
    monkeypatch.setattr(worker, "check_login", fake_login)
    stop, task = start(settings)

    async def idle_after_first_crawl() -> bool:
        async with sessions() as session:
            beat = (await health.heartbeats(session)).get("worker")
        return crawls == ["crawl"] and beat is not None and beat.data["state"] == "idle"

    await until(idle_after_first_crawl)
    async with sessions() as session:
        job = await jobs.request_job(session, "test_login")
    await until(job_state(sessions, job.id, JobState.FAILED), timeout=5)
    await finish(stop, task)

    assert crawls == ["crawl"] and len(logins) == 1
    async with sessions() as session:
        failed = await jobs.get_job(session, job.id)
    assert failed.error == "ILIAS hat die Anmeldung abgelehnt."
    assert failed.result == {"ok": False, "message": "ILIAS hat die Anmeldung abgelehnt."}


async def test_test_login_job_against_fake_ilias(sessions, settings, pinged, monkeypatch):
    fake = FakeIlias("uabcd", "secret pw")
    await fake.start()
    try:
        live = settings.model_copy(
            update={
                "ilias_url": fake.ilias_url,
                "ilias_username": "uabcd",
                "ilias_password": SecretStr("secret pw"),
                "crawl_interval_minutes": 0,  # no crawls: they would go to the real ILIAS
            }
        )
        async with sessions() as session:
            job = await jobs.request_job(session, "test_login")
        stop, task = start(live)
        await until(job_state(sessions, job.id, JobState.DONE, JobState.FAILED))
        await finish(stop, task)
    finally:
        await fake.stop()
    async with sessions() as session:
        done = await jobs.get_job(session, job.id)
    assert (done.state, done.error) == (JobState.DONE, None)
    assert done.result == {"ok": True, "message": "Anmeldung bei ILIAS erfolgreich."}
    assert fake.logins == 1


@pytest.mark.parametrize(
    ("outcome", "error"),
    [
        (CrawlResult(index=IndexReport(), download_ok=False), worker.CRAWL_FAILED),
        (TimeoutError(), worker.JOB_ERROR.format(error="TimeoutError")),
    ],
)
async def test_failed_crawl_job(sessions, settings, pinged, monkeypatch, outcome, error):
    async def fake_crawl(_settings, progress):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(worker, "crawl_once", fake_crawl)
    async with sessions() as session:
        job = await jobs.request_job(session, "crawl")
    stop, task = start(settings)
    await until(job_state(sessions, job.id, JobState.FAILED))
    await finish(stop, task)
    async with sessions() as session:
        failed = await jobs.get_job(session, job.id)
    assert failed.error == error
    assert pinged == []


async def test_job_outcome_survives_a_broken_crawl_record(sessions, settings, monkeypatch):
    """The crawl event can't be written: the job still gets its result."""

    async def fake_crawl(_settings, progress):
        return CrawlResult(index=IndexReport(), download_ok=None)

    async def broken_record(*_args, **_kwargs):
        raise ConnectionError("database down")

    monkeypatch.setattr(worker, "crawl_once", fake_crawl)
    monkeypatch.setattr(worker, "record_crawl", broken_record)
    monkeypatch.setattr(health, "ping", lambda _url: None)
    async with sessions() as session:
        job = await jobs.request_job(session, "crawl")
    stop, task = start(settings)
    await until(job_state(sessions, job.id, JobState.DONE))
    await finish(stop, task)
    async with sessions() as session:
        assert (await jobs.get_job(session, job.id)).result["status"] == "ok"


async def test_unexpected_job_error(sessions, settings, monkeypatch):
    async def broken_login(_settings):
        raise RuntimeError("boom")

    monkeypatch.setattr(worker, "check_login", broken_login)
    async with sessions() as session:
        job = await jobs.request_job(session, "test_login")
    stop, task = start(settings.model_copy(update={"crawl_interval_minutes": 0}))
    await until(job_state(sessions, job.id, JobState.FAILED))
    await finish(stop, task)
    async with sessions() as session:
        failed = await jobs.get_job(session, job.id)
    assert failed.error == worker.JOB_ERROR.format(error="RuntimeError")


async def test_stale_jobs_fail_at_start(sessions, settings):
    async with sessions() as session:
        job = await jobs.request_job(session, "crawl")
        await jobs.claim_next(session)  # running, as if a previous worker died
    stop, task = start(settings.model_copy(update={"crawl_interval_minutes": 0}))
    await until(job_state(sessions, job.id, JobState.FAILED))
    await finish(stop, task)
    async with sessions() as session:
        assert (await jobs.get_job(session, job.id)).error == jobs.STALE_ERROR


async def test_live_settings_apply_without_restart(sessions, settings, pinged, monkeypatch):
    """The worker re-reads its settings before each step: enabling the interval starts a
    crawl, the crawl sees the new credentials. A reload that fails keeps the old ones."""
    seen: list[str | None] = []
    current = {"crawl_interval_minutes": 0, "ilias_username": None}
    reloads = {"count": 0}

    async def fake_crawl(s, progress):
        seen.append(s.ilias_username)
        return CrawlResult(index=IndexReport(), download_ok=None)

    def reload(old: Settings) -> Settings:
        reloads["count"] += 1
        if reloads["count"] == 2:
            raise ValueError("invalid value in the env file")
        return old.model_copy(update=current)

    monkeypatch.setattr(worker, "crawl_once", fake_crawl)
    stop, task = start(settings, reload=reload)

    async def reloaded_a_few_times() -> bool:
        return reloads["count"] >= 4

    await until(reloaded_a_few_times)
    assert seen == []  # crawling disabled
    current.update(crawl_interval_minutes=60, ilias_username="unew")

    async def crawled() -> bool:
        return bool(seen)

    await until(crawled)
    await finish(stop, task)
    assert seen == ["unew"]


async def test_worker_survives_database_errors_while_polling(settings, monkeypatch):
    attempts: list[str] = []
    logged: list[str] = []
    real_claim = jobs.claim_next

    async def broken_claim(session):
        attempts.append("claim")
        if len(attempts) < 4:
            raise ConnectionError("database down")
        return await real_claim(session)

    async def broken_stale(_session, _before):
        raise ConnectionError("database down")

    monkeypatch.setattr(jobs, "claim_next", broken_claim)
    monkeypatch.setattr(jobs, "fail_stale", broken_stale)
    monkeypatch.setattr(worker.log, "exception", lambda msg, **_kw: logged.append(msg))
    monkeypatch.setattr(worker.log, "info", lambda msg, **_kw: logged.append(msg))
    stop, task = start(settings.model_copy(update={"crawl_interval_minutes": 0}))

    async def kept_polling() -> bool:
        assert not task.done()
        return len(attempts) >= 6

    await until(kept_polling)
    await finish(stop, task)
    # logged once while the database is down, once when it is back: no traceback per poll
    assert logged.count("could not look for jobs, retrying quietly") == 1
    assert logged.count("can look for jobs again") == 1
