"""Parts of the web app without HTTP: the same-origin check and the dashboard banner."""

import datetime as dt
from zoneinfo import ZoneInfo

import pytest

from athena.assignments import OpenSheet
from athena.db.models import Event
from athena.health import Beat, CrawlRecord
from athena.webapp.csrf import same_origin
from athena.webapp.dashboard import ago, alerts, crawl_view, sheet_views

TZ = ZoneInfo("Europe/Berlin")
NOW = dt.datetime(2026, 11, 11, 12, 0, tzinfo=TZ)


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"host": "umbrel.local:2000", "origin": "http://umbrel.local:2000"}, True),
        ({"host": "Umbrel.Local", "origin": "https://umbrel.local"}, True),
        ({"host": "athena:443", "origin": "https://athena"}, True),
        ({"host": "a.ts.net:8443", "referer": "https://a.ts.net:8443/modules"}, True),
        (
            {
                "host": "athena-web:8080",
                "origin": "http://umbrel.local",
                "x-forwarded-host": "umbrel.local",
            },
            True,
        ),
        ({"host": "x", "origin": "http://y", "x-forwarded-host": "z, x"}, False),
        ({"host": "umbrel.local:2000", "origin": "http://umbrel.local:3000"}, False),
        ({"host": "umbrel.local", "origin": "http://evil.example"}, False),
        ({"host": "umbrel.local", "origin": "null"}, False),
        ({"host": "umbrel.local", "origin": "umbrel.local"}, False),  # not a URL
        ({"host": "umbrel.local"}, False),
        ({"origin": "http://umbrel.local"}, False),  # no Host
    ],
)
def test_same_origin(headers, expected):
    assert same_origin(headers) is expected


def worker(started_hours_ago: float = 12, **data) -> Beat:
    started = (NOW - dt.timedelta(hours=started_hours_ago)).isoformat()
    return Beat(NOW - dt.timedelta(seconds=30), {"started_at": started} | data)


def record(hours: float, status: str = "ok", error: str | None = None) -> CrawlRecord:
    return CrawlRecord(NOW - dt.timedelta(hours=hours), status, error)


def titles(**kwargs) -> list[str]:
    args = {"beats": {"worker": worker()}, "last": record(1), "success_at": None, "interval": 180}
    args |= kwargs
    if args["success_at"] is None and args["last"] is not None and args["last"].status == "ok":
        args["success_at"] = args["last"].at
    return [a.title for a in alerts(NOW, TZ, **args)]


def test_alerts():
    assert titles() == []
    assert titles(beats={}) == ["Worker läuft nicht"]
    assert titles(last=record(1, "failed")) == ["Letzter Crawl fehlgeschlagen"]
    (error,) = alerts(NOW, TZ, {"worker": worker()}, record(1, "error", "Timeout"), None, 180)
    assert "internen Fehler abgebrochen (Timeout)" in error.text
    # no crawl for two intervals: the worker hangs (and the data is old)
    assert titles(last=record(7)) == ["Crawl hängt"]
    # the worker started an hour ago: not hanging, but the last success is old
    restarted = {"worker": worker(started_hours_ago=1)}
    assert titles(beats=restarted, last=record(7)) == ["Unterlagen veraltet"]
    # a crawl ran recently but the last success is old: stale
    stale = alerts(NOW, TZ, {"worker": worker()}, record(1, "ok"), NOW - dt.timedelta(hours=8), 180)
    assert [a.title for a in stale] == ["Unterlagen veraltet"]
    assert "Mi 11.11. 04:00 (vor 8 h)" in stale[0].text
    # crawling switched off: nothing is stale, a failure is still reported
    assert titles(last=record(30), interval=0) == []
    assert titles(last=record(30, "failed"), interval=0) == ["Letzter Crawl fehlgeschlagen"]
    assert titles(beats=restarted, last=None) == []  # first start: no crawl yet
    backup = Beat(NOW, {"ok": False, "error": "disk full"})
    assert titles(beats={"worker": worker(), "backup": backup}) == ["Backup"]


def test_ago():
    assert ago(NOW, NOW) == "gerade eben"
    assert ago(NOW - dt.timedelta(minutes=5), NOW) == "vor 5 min"
    assert ago(NOW - dt.timedelta(hours=3), NOW) == "vor 3 h"
    assert ago(NOW - dt.timedelta(days=3), NOW) == "vor 3 Tagen"


def test_crawl_view():
    at = NOW - dt.timedelta(hours=2)
    failed = crawl_view(
        Event(created_at=at, data={"status": "failed", "download_ok": False}), NOW, TZ
    )
    assert failed and failed.label == "ILIAS-Download fehlgeschlagen" and failed.state == "warn"
    assert failed.when == "Mi 11.11. 10:00 (vor 2 h)"
    error = crawl_view(Event(created_at=at, data={"status": "error", "error": "Timeout"}), NOW, TZ)
    assert error and error.label == "Fehler (Timeout)" and error.counts == ""
    assert not error.without_download
    added = [f"f{i}.pdf" for i in range(12)]
    ok = crawl_view(
        Event(created_at=at, data={"status": "ok", "added": added, "added_count": 60}), NOW, TZ
    )
    assert ok and ok.without_download and len(ok.added) == 10 and ok.more_added == 50
    assert crawl_view(None, NOW, TZ) is None


def test_sheet_views():
    sheets = [
        OpenSheet("os", "Betriebssysteme", 2, NOW + dt.timedelta(hours=20), 1),
        OpenSheet("os", "Betriebssysteme", 3, NOW + dt.timedelta(days=3), 1),
        OpenSheet("la", "Lineare Algebra", None, None, 1),
    ]
    urgent, later, unknown = sheet_views(sheets, NOW, TZ)
    assert urgent.urgent and urgent.due == "Do 12.11. 08:00 (morgen)"
    assert not later.urgent and later.sheet == "Blatt 3"
    assert unknown.sheet == "Blatt" and unknown.due == ""
