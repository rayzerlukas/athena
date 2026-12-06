import asyncio
import datetime as dt
import http.server
import threading

import pytest
from sqlalchemy import select

from athena import health
from athena.app import _health
from athena.config import Settings
from athena.db.models import Event
from athena.health import Beat, Problem
from athena.webapp.dashboard import Line, backup_line, worker_line

NOW = dt.datetime(2026, 11, 11, 12, 0, tzinfo=dt.UTC)
TZ = dt.UTC


def worker(age_minutes: float, started_hours_ago: float = 1, **data) -> Beat:
    started = (NOW - dt.timedelta(hours=started_hours_ago)).isoformat()
    return Beat(NOW - dt.timedelta(minutes=age_minutes), {"started_at": started} | data)


def ago(hours: float) -> dt.datetime:
    return NOW - dt.timedelta(hours=hours)


# --- problem -----------------------------------------------------------


def test_worker_without_heartbeat_is_down():
    found = health.problem(NOW, None, ago(1), 180)
    assert found and found.kind == "worker_down"
    found = health.problem(NOW, worker(6), ago(1), 180)
    assert found and found.kind == "worker_down" and "6 min" in found.text


def test_healthy_worker():
    assert health.problem(NOW, worker(0.5), ago(1), 180) is None
    # just started, no crawl finished yet
    assert health.problem(NOW, worker(0.5, started_hours_ago=0.2), None, 180) is None
    # crawling disabled: only the heartbeat counts
    assert health.problem(NOW, worker(0.5, started_hours_ago=100), None, 0) is None


def test_no_crawl_for_two_intervals():
    found = health.problem(NOW, worker(0.5, started_hours_ago=48), ago(6.5), 180)
    assert found and found.kind == "no_crawl"
    assert "6 h" in found.text and "3 h" in found.text
    # restarted recently: counted from the start, not from the old crawl
    assert health.problem(NOW, worker(0.5, started_hours_ago=1), ago(30), 180) is None
    # never finished a crawl since a start long ago
    found = health.problem(NOW, worker(0.5, started_hours_ago=7), None, 180)
    assert found and found.kind == "no_crawl"


def test_broken_start_time_is_ignored():
    beat = Beat(NOW, {"started_at": "yesterday"})
    assert health.problem(NOW, beat, None, 180) is None


# --- crawl_health (connector, #76) -------------------------------------------


def crawled(hours: float, status: str = "ok", error: str | None = None) -> health.CrawlRecord:
    return health.CrawlRecord(ago(hours), status, error)


def test_crawl_health_fresh():
    found = health.crawl_health(NOW, worker(0.5), crawled(1), ago(1), 180)
    assert found == health.CrawlHealth(True, ago(1), None, stale=False)


def test_crawl_health_stale_without_recent_success():
    found = health.crawl_health(NOW, worker(0.5), crawled(6.5), ago(6.5), 180)
    assert found.stale and found.last_error is None
    # never succeeded
    assert health.crawl_health(NOW, worker(0.5), None, None, 180).stale


def test_crawl_health_long_crawl_in_progress():
    """The interval is the wait after a crawl: a long crawl must not turn the data stale."""
    busy = worker(0.5, state="crawling")
    assert not health.crawl_health(NOW, busy, crawled(7), ago(7), 180).stale
    assert health.crawl_health(NOW, worker(0.5, state="idle"), crawled(7), ago(7), 180).stale
    # but not forever: a crawl that hangs makes it stale after three intervals
    assert health.crawl_health(NOW, busy, crawled(9.5), ago(9.5), 180).stale


def test_crawl_health_last_crawl_failed():
    found = health.crawl_health(NOW, worker(0.5), crawled(0.5, "failed"), ago(1), 180)
    assert found.stale and found.last_error == health.DOWNLOAD_FAILED
    error = crawled(0.5, "error", "X" * 500)
    found = health.crawl_health(NOW, worker(0.5), error, ago(1), 180)
    assert found.stale and found.last_error and "XXX" in found.last_error
    assert len(found.last_error) < 150  # kept short
    found = health.crawl_health(NOW, worker(0.5), crawled(0.5, "error"), ago(1), 180)
    assert found.last_error and "unknown" in found.last_error


def test_crawl_health_worker_down():
    found = health.crawl_health(NOW, worker(10), crawled(1), ago(1), 180)
    assert found.stale and found.last_error == health.WORKER_NOT_RUNNING
    # worker down wins over a failed crawl: it says why nothing changes any more
    found = health.crawl_health(NOW, None, crawled(1, "failed"), ago(2), 180)
    assert found.last_error == health.WORKER_NOT_RUNNING


def test_crawl_health_disabled():
    found = health.crawl_health(NOW, None, crawled(100, "failed"), ago(200), 0)
    assert found == health.CrawlHealth(False, ago(200), None, stale=False)


def test_crawl_health_uses_the_workers_interval():
    """The interval can change live (#87): the worker publishes it in its heartbeat; the
    web process's own setting is only the fallback."""
    # web process started with 180 min; the worker now crawls every 60 min
    found = health.crawl_health(NOW, worker(0.5, crawl_interval_minutes=60), None, ago(2.5), 180)
    assert found.stale
    assert not health.crawl_health(NOW, worker(0.5), None, ago(2.5), 180).stale  # fallback
    # crawling switched off in the web app: never stale
    off = health.crawl_health(NOW, worker(0.5, crawl_interval_minutes=0), None, ago(50), 180)
    assert off == health.CrawlHealth(False, ago(50), None, stale=False)
    # switched on although the web process started with 0
    assert health.crawl_health(NOW, worker(0.5, crawl_interval_minutes=60), None, None, 0).stale
    assert health.worker_interval(worker(0.5, crawl_interval_minutes=True), 7) == 7
    assert health.worker_interval(None, 7) == 7
    assert health.problem(NOW, worker(0.5, 5, crawl_interval_minutes=60), ago(3), 180) is not None


DOWN = Problem("worker_down", "down 6 min")
DOWN_LATER = Problem("worker_down", "down 11 min")
NO_CRAWL = Problem("no_crawl", "no crawl")


@pytest.mark.parametrize(
    ("seconds", "text"),
    [(-3, "0 s"), (42, "42 s"), (90, "1 min"), (7200, "2 h"), (3 * 86400, "3 Tagen")],
)
def test_fmt_age(seconds, text):
    assert health.fmt_age(dt.timedelta(seconds=seconds)) == text


# --- database ----------------------------------------------------------------


async def test_beat_upserts_and_check(sessions):
    async with sessions() as session:
        real_now = dt.datetime.now(dt.UTC)  # check() compares with the real clock
        await health.beat(session, "worker", {"state": "idle"}, now=real_now)
        await health.beat(session, "worker", {"state": "crawling"})
        await health.beat(session, "backup", now=real_now - dt.timedelta(hours=1))
        beats = await health.heartbeats(session)
    assert beats["worker"].data == {"state": "crawling"}
    assert await health.check(sessions, "worker")
    assert not await health.check(sessions, "backup")  # an hour old
    async with sessions() as session:
        assert await health.last_crawl_at(session) is None
        session.add(Event(source="crawler", action="crawl", entity="crawl", data={}))
        await session.commit()
        assert await health.last_crawl_at(session) is not None
        last, success_at = await health.last_crawls(session)
        assert last is not None and last.status == "?" and success_at is None
        data = {"status": "ok"}
        session.add(Event(source="crawler", action="crawl", entity="crawl", data=data))
        data = {"status": "error", "error": "OSError"}
        session.add(Event(source="crawler", action="crawl", entity="crawl", data=data))
        await session.commit()
        last, success_at = await health.last_crawls(session)
        assert last is not None and (last.status, last.error) == ("error", "OSError")
        assert success_at is not None


async def test_heartbeat_loop_beats_until_stopped(sessions):
    stop = asyncio.Event()
    calls = []

    def data():
        calls.append(1)
        if len(calls) == 2:
            stop.set()
        return {"n": len(calls)}

    await asyncio.wait_for(health.heartbeat_loop(sessions, "worker", data, stop, every=0.01), 5)
    async with sessions() as session:
        assert (await health.heartbeats(session))["worker"].data == {"n": 2}


async def test_heartbeat_loop_survives_database_errors():
    stop = asyncio.Event()

    def broken_sessions():
        stop.set()
        raise ConnectionError("database down")

    await asyncio.wait_for(health.heartbeat_loop(broken_sessions, "worker", dict, stop), 5)


async def test_health_command(sessions, migrated_db, capsys):
    settings = Settings(_env_file=None, database_url=migrated_db)
    assert await _health(settings, "worker") == 1
    async with sessions() as session:
        await health.beat(session, "worker")
    assert await _health(settings, "worker") == 0
    assert "worker: healthy" in capsys.readouterr().out


async def test_health_command_without_database(capsys):
    url = "postgresql+asyncpg://nobody@127.0.0.1:1/none"
    settings = Settings(_env_file=None, database_url=url)
    assert await _health(settings, "worker") == 1
    assert "worker: unknown" in capsys.readouterr().out


# --- ping ----------------------------------------------------------------------


def test_ping():
    hits = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.handle_request)
    thread.start()
    health.ping(f"http://127.0.0.1:{server.server_port}/ping-123")
    thread.join(5)
    server.server_close()
    assert hits == ["/ping-123"]
    health.ping(None)  # not configured: nothing happens
    health.ping("http://127.0.0.1:1/unreachable")  # failures are only logged


# --- dashboard -------------------------------------------------------------------


def test_worker_line():
    beat = Beat(
        NOW - dt.timedelta(seconds=20),
        {"state": "idle", "next_crawl_at": "2026-11-11T15:00:00+00:00"},
    )
    assert worker_line(beat, 180, NOW, TZ) == Line(
        "Worker", "ok", "läuft", ("vor 20 s", "nächster Crawl Mi 11.11. 15:00")
    )
    stale = Beat(NOW - dt.timedelta(minutes=30), {})
    assert worker_line(stale, 180, NOW, TZ).text == "meldet sich seit 30 min nicht"
    assert "crawlt gerade" in worker_line(Beat(NOW, {"state": "crawling"}), 180, NOW, TZ).detail
    off = worker_line(Beat(NOW, {"next_crawl_at": "x"}), 0, NOW, TZ)
    assert "automatisches Crawlen ist aus" in off.detail
    assert worker_line(Beat(NOW, {"next_crawl_at": "kaputt"}), 180, NOW, TZ).detail == ("vor 0 s",)
    assert worker_line(None, 180, NOW, TZ).text == "noch kein Lebenszeichen"


async def test_beat_events_are_not_logged(sessions):
    """Heartbeats live in their own table and never fill the event log."""
    async with sessions() as session:
        await health.beat(session, "worker")
        assert (await session.scalars(select(Event))).all() == []


# --- worker loop -----------------------------------------------------------------


@pytest.fixture
def worker_settings(migrated_db, tmp_path):
    return Settings(
        _env_file=None,
        database_url=migrated_db,
        crawl_interval_minutes=180,
        healthcheck_url="http://example.invalid/ping",
        data_dir=tmp_path,
    )


async def test_worker_cycle_beats_records_and_pings(sessions, worker_settings, monkeypatch):
    from athena import worker
    from athena.crawl_job import CrawlResult
    from athena.indexer import IndexReport

    stop = asyncio.Event()
    seen = {}
    recorded, pinged = [], []

    async def fake_crawl(settings, **_kwargs):
        # wait until the heartbeat task has written while crawling (no fixed sleep: CI is slow)
        for _ in range(500):
            async with sessions() as session:
                beat = (await health.heartbeats(session)).get("worker")
            if beat and beat.data.get("state") == "crawling":
                break
            await asyncio.sleep(0.01)
        seen["while_crawling"] = beat.data if beat else {}
        return CrawlResult(index=IndexReport(), download_ok=True)

    async def fake_record(settings, started_at, result, error, job_id=None):
        recorded.append((result.status, error))
        stop.set()
        return {}

    monkeypatch.setattr(worker, "crawl_once", fake_crawl)
    monkeypatch.setattr(worker, "record_crawl", fake_record)
    monkeypatch.setattr(health, "ping", pinged.append)
    await asyncio.wait_for(worker.run(worker_settings, stop), 10)

    assert seen["while_crawling"]["state"] == "crawling"
    assert recorded == [("ok", None)]
    assert pinged == ["http://example.invalid/ping"]


async def test_worker_survives_a_crawl_that_raises(sessions, worker_settings, monkeypatch):
    from athena import worker

    stop = asyncio.Event()
    recorded, pinged = [], []

    async def broken_crawl(settings, **_kwargs):
        raise TimeoutError

    async def fake_record(settings, started_at, result, error, job_id=None):
        recorded.append((result, error))
        stop.set()
        raise ConnectionError("database down")  # logged, the worker goes on

    monkeypatch.setattr(worker, "crawl_once", broken_crawl)
    monkeypatch.setattr(worker, "record_crawl", fake_record)
    monkeypatch.setattr(health, "ping", pinged.append)
    await asyncio.wait_for(worker.run(worker_settings, stop), 10)

    assert recorded == [(None, "TimeoutError")]
    assert pinged == []  # only successful cycles ping


def test_health_cli_exit_code(sessions, migrated_db, monkeypatch, capsys):
    from athena.app import main

    monkeypatch.setenv("ATHENA_DATABASE_URL", migrated_db)
    with pytest.raises(SystemExit) as exit_info:
        main(["health", "worker"])
    assert exit_info.value.code == 1
    assert capsys.readouterr().out.strip() == "worker: no heartbeat"  # no startup log line


# --- backups -----------------------------------------------------------------------


def backup(ok: bool = True, hours_since_success: float = 2, **data) -> Beat:
    last = (NOW - dt.timedelta(hours=hours_since_success)).isoformat()
    return Beat(NOW, {"ok": ok, "last_success": last, "file": "athena-2026-11-11.dump"} | data)


def test_backup_problem():
    assert health.backup_problem(NOW, None) is None  # backup service not deployed
    assert health.backup_problem(NOW, backup()) is None
    failed = health.backup_problem(NOW, backup(ok=False, error="connection refused"))
    assert failed and failed.kind == "backup_failed" and "connection refused" in failed.text
    missing = health.backup_problem(NOW, backup(hours_since_success=30))
    assert missing and missing.kind == "backup_missing" and "30 h" in missing.text
    # never succeeded, first attempt failed
    never = health.backup_problem(NOW, Beat(NOW, {"ok": False, "last_success": None}))
    assert never and never.kind == "backup_failed"


def test_backup_line():
    assert backup_line(backup(), NOW, TZ) == Line(
        "Backup", "ok", "ok", ("letztes Mi 11.11. 10:00", "athena-2026-11-11.dump")
    )
    assert backup_line(backup(file=None), NOW, TZ).detail == ("letztes Mi 11.11. 10:00",)
    failed = backup_line(backup(ok=False, error="<boom>"), NOW, TZ)
    assert (failed.state, failed.text, failed.note) == ("warn", "fehlgeschlagen", "<boom>")
    late = backup_line(backup(hours_since_success=50), NOW, TZ)
    assert (late.text, late.detail) == ("überfällig", ("letztes Mo 09.11. 10:00",))
    assert backup_line(Beat(NOW, {"ok": False, "error": "x"}), NOW, TZ).text == "fehlgeschlagen"
    assert backup_line(None, NOW, TZ).text == "nicht eingerichtet"
