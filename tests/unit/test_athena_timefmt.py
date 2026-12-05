import datetime as dt
from zoneinfo import ZoneInfo

from athena.timefmt import fmt_date, relative_days

TZ = ZoneInfo("Europe/Berlin")
NOW = dt.datetime(2026, 11, 11, 10, 0, tzinfo=dt.UTC)  # Wednesday


def test_fmt_date():
    assert fmt_date(dt.datetime(2026, 11, 16, 8, 0, tzinfo=dt.UTC), TZ) == "Mo 16.11. 09:00"
    assert fmt_date(dt.datetime(2026, 11, 16, 8, 0, tzinfo=dt.UTC), TZ, with_time=False) == (
        "Mo 16.11."
    )
    assert fmt_date(dt.date(2026, 11, 15), TZ) == "So 15.11."


def test_relative_days():
    assert relative_days(NOW + dt.timedelta(hours=3), NOW, TZ) == "heute"
    assert relative_days(NOW + dt.timedelta(days=1), NOW, TZ) == "morgen"
    assert relative_days(NOW + dt.timedelta(days=5), NOW, TZ) == "in 5 Tagen"
    assert relative_days(NOW - dt.timedelta(days=1), NOW, TZ) == "gestern"
    assert relative_days(NOW - dt.timedelta(days=4), NOW, TZ) == "vor 4 Tagen"
