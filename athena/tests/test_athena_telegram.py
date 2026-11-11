import datetime as dt
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from athena.assignments import Deadline, ExpectedSheet, ModuleStatus, OpenSheet, Overview
from athena.config import Settings
from athena.notify import CRAWL_FAILED, CRAWL_RECOVERED, crawl_alert
from athena.sync import sync_semesters
from athena.telegram_bot import abgabe_text, build_application, offen_text

from athena import telegram_text as text

TZ = ZoneInfo("Europe/Berlin")
NOW = dt.datetime(2025, 10, 22, 8, 0, tzinfo=TZ)


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["os", "5"], ("os", 5, None, None)),
        (["os", "#5", "18"], ("os", 5, Decimal(18), None)),
        (["os", "5", "17,5/20"], ("os", 5, Decimal("17.5"), Decimal(20))),
        (["os", "5", "0/20"], ("os", 5, Decimal(0), Decimal(20))),
        (["os", "5", "20/20"], ("os", 5, Decimal(20), Decimal(20))),
    ],
)
def test_parse_abgabe(args, expected):
    assert text.parse_abgabe(args) == expected


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ([], "Benutzung"),
        (["os"], "Benutzung"),
        (["os", "x"], "Benutzung"),
        (["os", "5", "a/b"], "Benutzung"),
        (["os", "5", "1/2/3"], "Benutzung"),
        (["os", "5", "NaN"], "Benutzung"),
        (["os", "5", "Infinity/20"], "Benutzung"),
        # Found in real use: these were accepted and stored.
        (["os", "0"], "beginnen bei 1"),
        (["os", "-2"], "beginnen bei 1"),
        (["os", "5", "-3"], "negativ"),
        (["os", "5", "25/20"], "Mehr Punkte als möglich: 25 von 20"),
        (["os", "5", "3/0"], "größer als 0"),
    ],
)
def test_parse_abgabe_rejects(args, message):
    with pytest.raises(text.UsageError, match=message):
        text.parse_abgabe(args)


def test_offen_text_lists_everything():
    overview = Overview(
        open_sheets=[
            OpenSheet(
                "os", "Betriebssysteme", 1, dt.datetime(2025, 10, 22, 23, 59, tzinfo=TZ), 1, more=2
            ),
            OpenSheet("ro", "Rechnerorg", 2, dt.datetime(2025, 10, 29, 23, 59, tzinfo=TZ), 1),
            OpenSheet("la", "Lineare <Algebra>", 1, None, 1),
        ],
        expected=[
            ExpectedSheet(
                "os",
                "Betriebssysteme",
                3,
                dt.date(2025, 10, 28),
                dt.datetime(2025, 11, 5, 23, 59, tzinfo=TZ),
            )
        ],
        deadlines=[
            Deadline("os", "Betriebssysteme", "exam_registration", NOW + dt.timedelta(days=8)),
            Deadline(
                "ro",
                "Rechnerorg",
                "exam",
                dt.datetime(2025, 11, 3, 0, 0, tzinfo=TZ),
                date_only=True,
            ),
        ],
    )
    message = text.offen(overview, NOW, TZ, "WS25/26")
    assert "Mi 22.10." in message
    assert (
        "❗ <b>Betriebssysteme</b> Blatt 1: Abgabe Mi 22.10. 23:59 (heute) (+2 weitere)" in message
    )
    assert "<b>Rechnerorg</b> Blatt 2: Abgabe Mi 29.10. 23:59 (in 7 Tagen)\n" in message
    assert "Lineare &lt;Algebra&gt;</b> Blatt 1: Abgabe unbekannt" in message  # HTML-escaped
    assert "Blatt 3: erscheint Di 28.10., Abgabe Mi 05.11. 23:59" in message
    assert "Klausuranmeldung bis" in message
    assert "Rechnerorg: Klausur Mo 03.11.\n" in message + "\n"  # no 00:00 for a date only


def test_offen_marks_estimated_deadlines():
    due = dt.datetime(2025, 10, 24, 23, 59, tzinfo=TZ)
    overview = Overview(
        open_sheets=[
            OpenSheet("os", "OS", 1, due, 1, due_source="rhythm"),
            OpenSheet("ro", "RO", 2, due, 1, due_source="ilias"),
        ]
    )
    message = text.offen(overview, NOW, TZ, "WS25/26")
    assert "<b>OS</b> Blatt 1: Abgabe Fr 24.10. 23:59 (in 2 Tagen, geschätzt)" in message
    assert "<b>RO</b> Blatt 2: Abgabe Fr 24.10. 23:59 (in 2 Tagen)" in message


def test_offen_text_when_nothing_is_open():
    message = text.offen(Overview(), NOW, TZ, "WS25/26")
    assert "Keine offenen Blätter" in message


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (Decimal("18.00"), "18"),
        (Decimal("17.50"), "17.5"),
        (Decimal("6.0"), "6"),
        (Decimal("20"), "20"),
        (50.0, "50"),
        (Decimal("100"), "100"),
    ],
)
def test_num_drops_database_scale(value, expected):
    assert text.num(value) == expected


def test_semester_text_with_database_decimals():
    """Regression (found by the E2E test): Numeric columns come back as 18.00 / 6.0."""
    status = ModuleStatus(
        "os", "Betriebssysteme", Decimal("6.0"), 1, 1, Decimal("18.00"), Decimal("20.00"), 50.0
    )
    message = text.semester([status], "WS25/26")
    assert "6 ECTS" in message
    assert "Punkte 18/20 (90 %) ✅ Zulassung ab 50 %" in message


def test_semester_text():
    statuses = [
        ModuleStatus("os", "Betriebssysteme", Decimal(6), 3, 2, Decimal(25), Decimal(40), 50),
        ModuleStatus("la", "Lineare Algebra", None, 0, 0, None, None, None),
    ]
    message = text.semester(statuses, "WS25/26")
    assert "Blätter: 2/3 abgegeben · Punkte 25/40 (62 %) ✅ Zulassung ab 50 %" in message
    assert "Lineare Algebra</b> (la)\n   Blätter: 0/0 abgegeben" in message


@pytest.mark.parametrize(
    ("previous", "current", "expected"),
    [
        (None, "ok", None),
        ("ok", "ok", None),
        (None, "failed", CRAWL_FAILED),
        ("ok", "failed", CRAWL_FAILED),
        ("failed", "failed", None),  # no repeated alerts
        ("failed", "ok", CRAWL_RECOVERED),
        ("error", "ok", CRAWL_RECOVERED),
    ],
)
def test_crawl_alert_only_on_changes(previous, current, expected):
    assert crawl_alert(previous, current) == expected


def test_crawl_alert_error_names_exception():
    assert "TimeoutError" in crawl_alert("ok", "error", "TimeoutError")


def settings(tmp_path, **overrides) -> Settings:
    values = {
        "telegram_bot_token": "123456:TEST",
        "telegram_chat_id": 42,
        "semesters_dir": tmp_path,
    } | overrides
    return Settings(_env_file=None, **values)


def test_build_application_registers_commands_and_daily_job(tmp_path):
    app = build_application(settings(tmp_path))
    commands = {c for h in app.handlers[0] for c in getattr(h, "commands", ())}
    assert {"offen", "abgabe", "semester", "hilfe", "start"} <= commands
    jobs = {j.name: j for j in app.job_queue.jobs()}
    assert set(jobs) == {"daily-offen", "heartbeat", "watch"}
    job = jobs["daily-offen"]
    assert job.trigger.fields[5].expressions[0].first == 7  # hour of the daily message


def test_without_chat_id_only_the_id_helper_is_registered(tmp_path):
    app = build_application(settings(tmp_path, telegram_chat_id=None))
    commands = {c for h in app.handlers[0] for c in getattr(h, "commands", ())}
    assert commands == {"start", "hilfe", "help"}
    # the heartbeat runs without a chat id too, so the container health check works
    assert [j.name for j in app.job_queue.jobs()] == ["heartbeat"]


def test_build_application_requires_token(tmp_path):
    with pytest.raises(ValueError, match="TOKEN"):
        build_application(settings(tmp_path, telegram_bot_token=None))


async def test_offen_and_abgabe_texts_against_database(sessions, tmp_path):
    (tmp_path / "ws25.yaml").write_text(
        "label: WS25/26\nstart: 2025-10-13\nend: 2026-02-13\n"
        "modules:\n  - id: os\n    name: Betriebssysteme\n"
        "    sheets: {release_weekday: tue, due_weekday: wed}\n"
    )
    from athena.semester import load_semesters

    async with sessions() as session:
        await sync_semesters(session, load_semesters(tmp_path), TZ)
    cfg = settings(tmp_path)

    message = await offen_text(cfg, sessions, NOW)
    assert "Keine offenen Blätter" in message
    # sheet 1 should be out (released Tue 14.10., due today) but isn't in ILIAS yet
    assert "Blatt 1: seit Di 14.10. erwartet, noch nicht in ILIAS" in message

    assert "abgegeben" in await abgabe_text(cfg, sessions, ["os", "2", "18/20"], NOW)
    assert "Unbekanntes Modul" in await abgabe_text(cfg, sessions, ["xx", "1"], NOW)
    assert "Benutzung" in await abgabe_text(cfg, sessions, ["os"], NOW)


async def test_texts_without_semester(sessions, tmp_path):
    message = await offen_text(settings(tmp_path), sessions, NOW)
    assert "Noch kein Semester" in message


def test_env_example_loads_with_empty_values(tmp_path, monkeypatch):
    """Copying .env.example unchanged must not crash (empty values = not set)."""
    from pathlib import Path

    example = Path(__file__).parents[2] / ".env.example"
    (tmp_path / ".env").write_text(example.read_text())
    monkeypatch.chdir(tmp_path)
    for key in [k for k in __import__("os").environ if k.startswith("ATHENA_")]:
        monkeypatch.delenv(key)
    loaded = Settings.load()
    assert loaded.telegram_chat_id is None
    assert loaded.mcp_token is None
    assert loaded.ilias_totp_secret is None
    assert not loaded.ilias_configured
