"""Parts of the web app without HTTP: the same-origin check alerts, the state of syncing,
the overview and the semester map."""

import datetime as dt
from zoneinfo import ZoneInfo

import pytest

from athena.assignments import is_finished
from athena.db.models import Item, ItemKind, Job, JobKind, JobState, Module
from athena.health import Beat, CrawlRecord
from athena.webapp.csrf import same_origin
from athena.webapp.dashboard import module_views, mood
from athena.webapp.semester import MAX_WEEKS, semester_map
from athena.webapp.site import STATIC
from athena.webapp.status import alerts, sync_state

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
    assert titles(beats={}) == ["Worker not running"]
    # a failed sync is said by the sync line (`test_sync_state`), not a second time here
    assert titles(last=record(1, "failed")) == []
    # no crawl for two intervals: the worker hangs (and the data is old)
    assert titles(last=record(7)) == ["Sync stuck"]
    # the worker started an hour ago: not hanging, but the last success is old
    restarted = {"worker": worker(started_hours_ago=1)}
    assert titles(beats=restarted, last=record(7)) == ["Data out of date"]
    # a crawl ran recently but the last success is old: stale
    stale = alerts(NOW, TZ, {"worker": worker()}, record(1, "ok"), NOW - dt.timedelta(hours=8), 180)
    assert [a.title for a in stale] == ["Data out of date"]
    assert "04:00" in stale[0].text
    assert titles(last=record(30), interval=0) == []  # crawling switched off
    assert titles(beats=restarted, last=None) == []  # first start: no crawl yet
    backup = Beat(NOW, {"ok": False, "error": "disk full"})
    assert titles(beats={"worker": worker(), "backup": backup}) == ["Backup"]


def sync(job: Job | None = None, beat: Beat | None = None, last=None, synced_at=None):
    return sync_state(NOW, TZ, job, beat or worker(), last, synced_at)


def crawl_job(state: JobState, ended_minutes_ago: float | None = None, **values) -> Job:
    ended = NOW - dt.timedelta(minutes=ended_minutes_ago) if ended_minutes_ago else None
    return Job(id=1, kind=JobKind.CRAWL, state=state, requested_at=NOW, finished_at=ended, **values)


def test_sync_state():
    assert (sync().state, sync().text) == ("none", "Not synced yet")
    ok = sync(last=record(2), synced_at=record(2).at)
    assert (ok.state, ok.text, ok.short) == ("ok", "Last sync 10:00, OK", "Synced 10:00")

    failed = sync(last=record(1, "failed"), synced_at=record(26).at)
    assert failed.state == "bad" and failed.check_login and failed.short == "Sync failed"
    assert "(11:00): ILIAS rejected the login" in failed.text
    assert failed.note == "Last good sync: Yesterday, 10:00"
    error = sync(last=record(1, "error", "Timeout"))
    assert "internal error (Timeout)" in error.text and not error.check_login

    crawling = sync(beat=worker(state="crawling"), last=record(2))
    assert (crawling.state, crawling.job, crawling.poll) == ("run", None, True)
    running = sync(crawl_job(JobState.RUNNING, progress="download"), last=record(2))
    assert running.state == "run" and running.text == "Syncing: downloading" and running.job
    done = sync(
        crawl_job(JobState.DONE, 1, result={"status": "ok", "note": "no_credentials"}),
        last=record(0.1),
    )
    assert done.state == "ok" and "no ILIAS login" in done.note
    # the worker stopped during the job, so there is no crawl of its own
    stopped = sync(crawl_job(JobState.FAILED, 1, error="The worker stopped"), last=record(2))
    assert (stopped.state, stopped.text) == ("bad", "Sync failed: The worker stopped")
    # an hour later, or after a newer crawl, only the last crawl counts
    old = crawl_job(JobState.FAILED, 90, error="The worker stopped")
    assert sync(old, last=record(2)).state == "ok"
    assert sync(crawl_job(JobState.FAILED, 30, error="x"), last=record(0.1)).state == "ok"


def test_a_crawl_without_a_download_is_no_sync():
    """The worker crawls right after its first start: `ok`, but nothing was downloaded."""
    nothing = CrawlRecord(NOW, "ok", downloaded=False)
    assert (sync(last=nothing).state, sync(last=nothing).text) == ("none", "Not synced yet")
    job = crawl_job(JobState.DONE, 1, result={"note": "no_credentials"})
    assert "no ILIAS login" in sync(job, last=nothing).note
    assert sync(last=nothing, synced_at=record(2).at).text == "Last sync 10:00, OK"


def test_jobs_and_a_dead_worker():
    dead = Beat(NOW - dt.timedelta(hours=2), {"state": "crawling"})
    running = sync(crawl_job(JobState.RUNNING), beat=dead, last=record(3))
    assert (running.state, running.text) == ("bad", "Syncing: The worker does not respond.")
    assert running.job and running.job.active and not running.job.poll
    assert running.short == "Worker not running"  # in the header of the other pages
    # waiting long is normal while the worker is alive (a long crawl)
    waiting = crawl_job(JobState.QUEUED)
    waiting.requested_at = NOW - dt.timedelta(minutes=11)
    assert sync(waiting).state == "run" and "does not respond" not in sync(waiting).text
    assert sync(waiting, beat=dead).state == "bad"


def item(id: int, days: float | None = None, number: int | None = 1, **values) -> Item:
    due = None if days is None else NOW + dt.timedelta(days=days)
    values = {"created_at": NOW - dt.timedelta(days=1)} | values
    return Item(
        id=id, module_id=1, kind=ItemKind.EXERCISE_SHEET, number=number, due_at=due, **values
    )


def finished(item: Item) -> bool:
    return is_finished(item, NOW, 14)


def test_module_views_order_and_progress():
    names = ["done", "undated", "later", "next"]
    done, undated, later, nxt = (Module(id=i, key=k, name=k) for i, k in enumerate(names))
    views = module_views(
        [
            (done, [item(1, -1), item(2, 5, 2, submitted=True)]),
            (undated, [item(3, number=None, title="Projekt"), item(4, number=7)]),
            (later, [item(5, 4), item(6, 3, 2), item(7, -3, 3)]),
            (nxt, [item(8, 1)]),
        ],
        NOW,
        TZ,
        finished,
    )
    assert [v.key for v in views] == ["next", "later", "undated", "done"]
    assert [(v.finished, v.total) for v in views] == [(0, 1), (1, 3), (0, 2), (2, 2)]
    assert [(s.label, s.due) for s in views[1].open] == [
        ("Sheet 2", "Sat 14 Nov, 12:00"),
        ("Sheet 1", "Sun 15 Nov, 12:00"),
    ]
    assert [(s.label, s.due) for s in views[2].open] == [("Projekt", ""), ("Sheet 7", "")]


def test_mood():
    assert mood([item(1, 1)], False, NOW, TZ) == "up"
    assert mood([item(1, 2), item(2)], False, NOW, TZ) == "calm"
    assert mood([], False, NOW, TZ) == "sleep"
    assert mood([], True, NOW, TZ) == "read"


def test_semester_map():
    module = Module(id=1, key="os", name="Betriebssysteme")
    empty = Module(id=2, key="la", name="Lineare Algebra")
    sheets = [item(1, -14), item(2, -7, 2), item(3, -7, 3), item(4, 14, 4), item(5, number=None)]
    columns, (row,), first = semester_map([(empty, []), (module, sheets)], NOW, TZ, finished)
    # weeks from the first to the last deadline, without gaps, then the undated sheets
    assert [(c.day, c.month) for c in columns] == [
        ("26", "Oct"),
        ("2", "Nov"),
        ("9", "Nov"),
        ("16", "Nov"),
        ("23", "Nov"),
        ("No date", ""),
    ]
    assert [c.now for c in columns] == [False, False, True, False, False, False]
    assert [[m.id for m in cell] for cell in row.cells] == [[1], [2, 3], [], [], [4], [5]]
    assert (row.finished, row.total) == (3, 5)
    assert first and (first.id, first.title, first.state, first.eye) == (
        4,
        "OS Sheet 4",
        "Open",
        "n",
    )
    assert row.cells[0][0].eye == "d" and row.cells[5][0].eye == "o"
    assert row.cells[5][0].number == "?"


def test_semester_map_limits():
    module = Module(id=1, key="os", name="Betriebssysteme")
    assert semester_map([(module, [])], NOW, TZ, finished) == ([], [], None)
    # a sheet from last year doesn't stretch the map: it shares the column "Earlier"
    columns, (row,), first = semester_map(
        [(module, [item(1, -400), item(2, -2, 2)])], NOW, TZ, finished
    )
    assert len(columns) == MAX_WEEKS + 1 and columns[0].day == "Earlier"
    assert [m.id for m in row.cells[0]] == [1] and first and first.id == 2
    css = (STATIC / "app.css").read_text()
    assert f".w{MAX_WEEKS + 3}{{" in css  # "Earlier", "Later" and "No date" on top
    # long after the semester the map ends with the last sheet
    columns, _, first = semester_map(
        [(module, [item(1, -100), item(2, -93, 2)])], NOW, TZ, finished
    )
    assert len(columns) == 2 and not any(c.now for c in columns) and first and first.id == 2
    # only undated sheets
    columns, _, _ = semester_map([(module, [item(1)])], NOW, TZ, finished)
    assert [c.day for c in columns] == ["No date"]


def test_semester_map_keeps_the_current_week():
    """A single deadline far away doesn't push the current weeks off the map."""
    module = Module(id=1, key="os", name="Betriebssysteme")
    sheets = [item(1, -14), item(2, 1, 2), item(3, 276, 3)]
    columns, (row,), first = semester_map([(module, sheets)], NOW, TZ, finished)
    assert [c.day for c in columns] == ["26", "2", "9", "Later"]
    assert [[m.id for m in cell] for cell in row.cells] == [[1], [], [2], [3]]
    assert first and first.id == 2
    # both ends: the last weeks before now stay, too
    sheets = [item(1, -400), item(2, -100, 2), item(3, 1, 3), item(4, 276, 4)]
    columns, (row,), _ = semester_map([(module, sheets)], NOW, TZ, finished)
    assert (columns[0].day, columns[-1].day) == ("Earlier", "Later")
    assert any(c.now for c in columns) and len(columns) <= MAX_WEEKS + 2
    assert [m.id for m in row.cells[0]] == [1] and [m.id for m in row.cells[-1]] == [4]


def test_an_old_sheet_without_a_deadline_is_finished():
    module = Module(id=1, key="os", name="Betriebssysteme")
    old = item(1, created_at=NOW - dt.timedelta(days=15))
    sheets = [(module, [old, item(2, number=2)])]
    (view,) = module_views(sheets, NOW, TZ, finished)
    assert (view.finished, [s.label for s in view.open]) == (1, ["Sheet 2"])
    _, (row,), first = semester_map(sheets, NOW, TZ, finished)
    assert [(m.due, m.state, m.eye) for m in row.cells[0]] == [
        ("No date", "Finished", "d"),
        ("No date", "Open", "o"),
    ]
    assert first and first.id == 2
