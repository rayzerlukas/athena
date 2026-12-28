import datetime as dt
from zoneinfo import ZoneInfo

from athena.timefmt import fmt_past, fmt_when

TZ = ZoneInfo("Europe/Berlin")
NOW = dt.datetime(2026, 11, 11, 10, 0, tzinfo=dt.UTC)  # Wednesday


def test_fmt_when():
    assert fmt_when(NOW + dt.timedelta(hours=3), NOW, TZ) == "Today, 14:00"
    assert fmt_when(NOW + dt.timedelta(days=1), NOW, TZ) == "Tomorrow, 11:00"
    # local days: 23:30 UTC is already the day after tomorrow in Berlin
    assert (
        fmt_when(dt.datetime(2026, 11, 12, 23, 30, tzinfo=dt.UTC), NOW, TZ) == "Fri 13 Nov, 00:30"
    )
    assert fmt_when(dt.datetime(2027, 1, 14, 22, 59, tzinfo=dt.UTC), NOW, TZ) == "Thu 14 Jan, 23:59"
    assert fmt_when(NOW - dt.timedelta(days=365), NOW, TZ) == "Tue 11 Nov 2025, 11:00"


def test_fmt_past():
    assert fmt_past(NOW - dt.timedelta(hours=2), NOW, TZ) == "09:00"
    assert fmt_past(NOW - dt.timedelta(days=1), NOW, TZ) == "Yesterday, 11:00"
