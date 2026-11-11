import asyncio
import datetime as dt
import http.server
import threading
from types import SimpleNamespace

import pytest
from athena.app import _health
from athena.config import Settings
from athena.db.models import Event
from athena.health import Beat, Problem
from athena.status_page import render_processes
from athena.telegram_bot import build_application
from sqlalchemy import select

from athena import health

NOW = dt.datetime(2026, 11, 11, 12, 0, tzinfo=dt.UTC)
TZ = dt.UTC


def worker(age_minutes: float, started_hours_ago: float = 1, **data) -> Beat:
    started = (NOW - dt.timedelta(hours=started_hours_ago)).isoformat()
    return Beat(NOW - dt.timedelta(minutes=age_minutes), {"started_at": started} | data)


def ago(hours: float) -> dt.datetime:
    return NOW - dt.timedelta(hours=hours)


# --- problem / watch_alert ---------------------------------------------------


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


DOWN = Problem("worker_down", "down 6 min")
DOWN_LATER = Problem("worker_down", "down 11 min")
NO_CRAWL = Problem("no_crawl", "no crawl")


@pytest.mark.parametrize(
    ("previous", "current", "expected"),
    [
        (None, None, None),
        (None, DOWN, "down 6 min"),  # first check after start reports problems
        (DOWN, DOWN_LATER, None),  # same problem, only the age changed
        (DOWN, NO_CRAWL, "no crawl"),
        (DOWN, None, health.HEALTH_RECOVERED),
    ],
)
def test_watch_alert_only_on_changes(previous, current, expected):
    assert health.watch_alert(previous, current) == expected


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
        await health.beat(session, "bot", now=real_now - dt.timedelta(hours=1))
        beats = await health.heartbeats(session)
    assert beats["worker"].data == {"state": "crawling"}
    assert await health.check(sessions, "worker")
    assert not await health.check(sessions, "bot")  # an hour old
    async with sessions() as session:
        assert await health.last_crawl_at(session) is None
        session.add(Event(source="crawler", action="crawl", entity="crawl", data={}))
        await session.commit()
        assert await health.last_crawl_at(session) is not None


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
    assert await _health(settings, "bot") == 1
    assert "bot: unknown" in capsys.readouterr().out


# --- bot watch job -------------------------------------------------------------


async def test_bot_watch_alerts_once_and_on_recovery(sessions, tmp_path):
    settings = Settings(
        _env_file=None,
        telegram_bot_token="123456:TEST",
        telegram_chat_id=42,
        semesters_dir=tmp_path,
        crawl_interval_minutes=180,
    )
    app = build_application(settings)
    watch = next(j for j in app.job_queue.jobs() if j.name == "watch").callback
    sent: list[str] = []

    async def send_message(chat_id, text, **_):
        assert chat_id == 42
        sent.append(text)

    context = SimpleNamespace(
        application=SimpleNamespace(bot_data={"sessions": sessions}),
        bot_data={},
        bot=SimpleNamespace(send_message=send_message),
    )
    await watch(context)  # no heartbeat at all
    await watch(context)
    assert len(sent) == 1 and "Worker meldet sich" in sent[0]

    async with sessions() as session:
        await health.beat(session, "worker", {"started_at": dt.datetime.now(dt.UTC).isoformat()})
    await watch(context)
    assert sent[1] == health.HEALTH_RECOVERED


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


# --- status page -----------------------------------------------------------------


def test_render_processes():
    beats = {
        "worker": Beat(
            NOW - dt.timedelta(seconds=20),
            {"state": "idle", "next_crawl_at": "2026-11-11T15:00:00+00:00"},
        ),
        "bot": Beat(NOW - dt.timedelta(minutes=30), {}),
    }
    html = render_processes(beats, NOW, TZ)
    assert (
        "Worker: <span class='ok'>läuft</span> (vor 20 s) · nächster Crawl Mi 11.11. 15:00" in html
    )
    assert "Telegram-Bot: <span class='warn'>meldet sich seit 30 min nicht</span>" in html
    crawling = {"worker": Beat(NOW, {"state": "crawling"})}
    html = render_processes(crawling, NOW, TZ)
    assert "crawlt gerade" in html and "noch kein Lebenszeichen" in html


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
    from athena.crawl_job import CrawlResult
    from athena.indexer import IndexReport

    from athena import app

    stop = asyncio.Event()
    seen = {}
    recorded, pinged = [], []

    async def fake_crawl(settings):
        await asyncio.sleep(0.05)  # let the heartbeat task write while crawling
        async with sessions() as session:
            seen["while_crawling"] = (await health.heartbeats(session))["worker"].data
        return CrawlResult(index=IndexReport(), download_ok=True)

    async def fake_record(settings, started_at, result, error):
        recorded.append((result.status, error))
        stop.set()

    monkeypatch.setattr(app, "crawl_once", fake_crawl)
    monkeypatch.setattr(app, "record_crawl", fake_record)
    monkeypatch.setattr(health, "ping", pinged.append)
    await asyncio.wait_for(app._worker(worker_settings, stop), 10)

    assert seen["while_crawling"]["state"] == "crawling"
    assert recorded == [("ok", None)]
    assert pinged == ["http://example.invalid/ping"]


async def test_worker_alerts_when_the_crawl_raises(sessions, worker_settings, monkeypatch):
    from athena import app, notify

    stop = asyncio.Event()
    alerts, pinged = [], []

    async def broken_crawl(settings):
        raise TimeoutError

    async def fake_record(settings, started_at, result, error):
        stop.set()
        raise ConnectionError("database down")  # logged, the worker goes on

    async def fake_send(settings, text):
        alerts.append(text)

    monkeypatch.setattr(app, "crawl_once", broken_crawl)
    monkeypatch.setattr(app, "record_crawl", fake_record)
    monkeypatch.setattr(notify, "send", fake_send)
    monkeypatch.setattr(health, "ping", pinged.append)
    await asyncio.wait_for(app._worker(worker_settings, stop), 10)

    assert len(alerts) == 1 and "TimeoutError" in alerts[0]
    assert pinged == []  # only successful cycles ping


def test_health_cli_exit_code(sessions, migrated_db, monkeypatch, capsys):
    from athena.app import main

    monkeypatch.setenv("ATHENA_DATABASE_URL", migrated_db)
    with pytest.raises(SystemExit) as exit_info:
        main(["health", "bot"])
    assert exit_info.value.code == 1
    assert capsys.readouterr().out.strip() == "bot: no heartbeat"  # no startup log line


async def test_bot_heartbeat_job(sessions, tmp_path):
    settings = Settings(_env_file=None, telegram_bot_token="123456:TEST", semesters_dir=tmp_path)
    app = build_application(settings)
    beat_job = next(j for j in app.job_queue.jobs() if j.name == "heartbeat").callback
    await beat_job(SimpleNamespace(application=SimpleNamespace(bot_data={"sessions": sessions})))
    assert await health.check(sessions, "bot")

    def broken():
        raise ConnectionError("database down")

    # a database outage is logged, not raised
    await beat_job(SimpleNamespace(application=SimpleNamespace(bot_data={"sessions": broken})))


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


def test_render_backup():
    html = render_processes({"backup": backup()}, NOW, TZ)
    assert (
        "Backup: <span class='ok'>ok</span> (letztes Mi 11.11. 10:00, athena-2026-11-11.dump)"
        in html
    )
    html = render_processes({"backup": backup(ok=False, error="<boom>")}, NOW, TZ)
    assert "Backup: <span class='warn'>fehlgeschlagen</span> (&lt;boom&gt;)" in html
    html = render_processes({"backup": backup(hours_since_success=50)}, NOW, TZ)
    assert "Backup: <span class='warn'>überfällig</span> (letztes Mo 09.11. 10:00)" in html
    html = render_processes({"backup": Beat(NOW, {"ok": False, "error": "x"})}, NOW, TZ)
    assert "fehlgeschlagen" in html
    assert "Backup: <span class='muted'>nicht eingerichtet</span>" in render_processes({}, NOW, TZ)


async def test_bot_watch_reports_backup_problems_separately(sessions, tmp_path):
    settings = Settings(
        _env_file=None,
        telegram_bot_token="123456:TEST",
        telegram_chat_id=42,
        semesters_dir=tmp_path,
        crawl_interval_minutes=0,
    )
    app = build_application(settings)
    watch = next(j for j in app.job_queue.jobs() if j.name == "watch").callback
    sent: list[str] = []

    async def send_message(chat_id, text, **_):
        sent.append(text)

    context = SimpleNamespace(
        application=SimpleNamespace(bot_data={"sessions": sessions}),
        bot_data={},
        bot=SimpleNamespace(send_message=send_message),
    )
    real_now = dt.datetime.now(dt.UTC)
    async with sessions() as session:
        await health.beat(session, "worker", {"started_at": real_now.isoformat()})
        await health.beat(session, "backup", {"ok": False, "error": "disk full"})
    await watch(context)
    await watch(context)
    assert len(sent) == 1 and "disk full" in sent[0]  # worker fine, backup reported once

    async with sessions() as session:
        await health.beat(session, "backup", {"ok": True, "last_success": real_now.isoformat()})
    await watch(context)
    assert sent[1] == health.BACKUP_RECOVERED
