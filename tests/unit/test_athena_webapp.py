"""The admin web app (`athena.webapp`): every page and form, with Starlette's
TestClient. Writes go through POST forms with CSRF protection (`athena.webapp.csrf`)."""

import datetime as dt
import re
from pathlib import Path

import httpx
import pytest
from conftest import SECRET, TOKEN, TZ
from sqlalchemy import select, update
from starlette.testclient import TestClient

from athena import env_file, health, jobs, live_config
from athena.config import Settings
from athena.db.models import Event, File, Item, ItemKind, Job, JobState, Module
from athena.extract import extract_pending
from athena.indexer import index_files
from athena.modules import add_module
from athena.submissions import apply_submissions
from athena.webapp.csrf import COOKIE, FIELD

ORIGIN = "http://testserver"


def token(http: TestClient, path: str = "/settings") -> str:
    page = http.get(path)
    match = re.search(rf'name="{FIELD}" value="([0-9a-f]+)"', page.text)
    assert match, page.text
    return match.group(1)


def post(
    http: TestClient,
    path: str,
    data: dict[str, str] | None = None,
    *,
    page: str = "/settings",
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    """POST a form as the browser would: token from `page`, same-origin `Origin`."""
    form = {FIELD: token(http, page), **(data or {})}
    return http.post(path, data=form, headers={"Origin": ORIGIN, **(headers or {})})


async def populate(sessions, data_dir: Path, pdf) -> None:
    os_dir = data_dir / "os"
    (os_dir / "Submission").mkdir(parents=True)
    (os_dir / "VL03_Speicher.pdf").write_bytes(pdf(["Einleitung", "Seitentabellen und TLB"]))
    (os_dir / "Blatt01.pdf").write_bytes(pdf(["Aufgabe 1: Scheduling"]))
    (os_dir / "Blatt02.pdf").write_bytes(pdf(["Aufgabe 1: Deadlocks"]))
    (os_dir / "Blatt03.pdf").write_bytes(pdf(["Aufgabe 1: Paging"]))  # no ILIAS deadline
    (os_dir / "Submission" / "Blatt01_Tut3.pdf").write_bytes(pdf(["Meine Lösung"]))
    (os_dir / "Scan.pdf").write_bytes(pdf([""]))
    (os_dir / "Kaputt.pdf").write_bytes(b"not a pdf")
    async with sessions() as session:
        await add_module(session, "os", [1], "Betriebssysteme")
        await index_files(session, data_dir)
        await extract_pending(session, data_dir)
        await apply_submissions(session)
        sheet = await session.scalar(
            select(Item).where(Item.kind == ItemKind.EXERCISE_SHEET, Item.number == 2)
        )
        assert sheet is not None
        sheet.due_at, sheet.due_source = dt.datetime.now(TZ) + dt.timedelta(days=3), "ilias"
        session.add(
            Event(
                source="crawler",
                action="crawl",
                entity="crawl",
                data={
                    "status": "ok",
                    "download_ok": True,
                    "added": ["os/Blatt02.pdf"],
                    "added_count": 1,
                    "changed_count": 0,
                    "extracted_count": 4,
                },
            )
        )
        await session.commit()
        await health.beat(session, "worker", {"state": "idle", "crawl_interval_minutes": 180})


async def sheet_id(sessions, number: int) -> int:
    async with sessions() as session:
        found = await session.scalar(select(Item.id).where(Item.number == number))
    assert found is not None
    return found


async def a_module(sessions) -> None:
    async with sessions() as session:
        await add_module(session, "os", [1], "Betriebssysteme")


async def web_events(sessions) -> list[Event]:
    async with sessions() as session:
        rows = await session.scalars(select(Event).where(Event.source == "web").order_by(Event.id))
        return list(rows.all())


# --- dashboard ----------------------------------------------------------------------


async def test_overview(sessions, client, data_dir, pdf):
    await populate(sessions, data_dir, pdf)
    page = client().get("/")
    assert page.status_code == 200
    html = page.text
    assert '<html lang="en">' in html and 'role="alert"' not in html
    assert "<h1>2 open sheets</h1>" in html
    due = dt.datetime.now(TZ) + dt.timedelta(days=3)
    assert re.search(rf"<b>Sheet 2</b><span>\w{{3}} {due.day} \w{{3}}, {due:%H:%M}</span>", html)
    assert '<b>Sheet 3</b><span class="dim">No date</span>' in html
    assert "<b>Sheet 1</b>" not in html  # submitted in ILIAS
    assert '<progress max="3" value="1" aria-label="Finished"></progress>1 of 3 finished' in html
    assert re.search(r"Last sync \d\d:\d\d, OK", html)
    assert ">Sync now</button>" in html and "Sync now</button>" in html
    assert "<script>" not in html and "style=" not in html  # only from /static (CSP)
    assert "script-src 'self'" in page.headers["content-security-policy"]
    assert page.headers["x-content-type-options"] == "nosniff"
    assert COOKIE in page.cookies


async def test_a_sheet_finishes_when_its_deadline_passes(sessions, client, data_dir, pdf):
    """Nobody marks sheets: overview, progress and semester map follow the deadline."""
    await populate(sessions, data_dir, pdf)
    second, third = await sheet_id(sessions, 2), await sheet_id(sessions, 3)
    past = dt.datetime.now(TZ) - dt.timedelta(minutes=1)
    async with sessions() as session:
        await session.execute(update(Item).where(Item.id == second).values(due_at=past))
        await session.commit()
    http = client()
    html = http.get("/").text
    assert "<h1>1 open sheet</h1>" in html and "2 of 3 finished" in html
    assert "<b>Sheet 2</b>" not in html and "<b>Sheet 3</b>" in html  # no date: stays open
    assert 'data-show="state">Finished<' in http.get(f"/semester?sheet={second}").text
    assert 'data-show="state">Open<' in http.get(f"/semester?sheet={third}").text
    assert http.post(f"/sheets/{third}", data={"submitted": "1"}).status_code == 404


async def test_overview_empty_database(client, env):
    """First start with the ILIAS login and the token set: only the modules are missing,
    and nothing can be synced yet."""
    html = client().get("/").text
    assert "<h1>One step to go</h1>" in html
    assert '<a class="b go" href="/modules">Add modules</a>' in html
    assert "Sync now" not in html and "Nothing open" not in html
    assert "Worker not running" in html  # no heartbeat yet


async def test_overview_before_the_first_crawl(sessions, client):
    await a_module(sessions)
    html = client().get("/").text
    assert "<h1>Ready to go</h1>" in html
    assert re.search(r'<button class="b go" type="submit">.*?Start first sync</button>', html, re.S)


async def test_first_start_after_the_workers_first_crawl(sessions, client, env):
    """The worker crawls right after its start. Without a login or modules nothing is
    downloaded: the first-start screens stay."""
    async with sessions() as session:
        await health.beat(session, "worker", {"state": "crawling"})
    http = client()
    assert "<h1>One step to go</h1>" in http.get("/").text  # also while it runs
    async with sessions() as session:
        await health.beat(session, "worker", {"state": "idle"})
        nothing = {"status": "ok", "download_ok": None}
        session.add(Event(source="crawler", action="crawl", data=nothing))
        await session.commit()
    assert "<h1>One step to go</h1>" in http.get("/").text
    await a_module(sessions)
    html = http.get("/").text
    assert "<h1>Ready to go</h1>" in html and "Start first sync" in html
    assert "Not synced yet" in http.get("/modules").text


async def test_files_indexed_without_a_login_are_shown(sessions, client, env, data_dir, pdf):
    env.write_text("")
    (data_dir / "os").mkdir()
    (data_dir / "os" / "Blatt01.pdf").write_bytes(pdf(["Aufgabe 1"]))
    await a_module(sessions)
    async with sessions() as session:
        await index_files(session, data_dir)
        nothing = {"status": "ok", "download_ok": None}
        session.add(Event(source="crawler", action="crawl", data=nothing))
        await session.commit()
    html = client().get("/").text
    assert "<h1>1 open sheet</h1>" in html and "Not synced yet" in html
    assert "ILIAS login" in html  # the step left


async def test_a_scheduled_crawl_is_polled(sessions, client, data_dir, pdf):
    await populate(sessions, data_dir, pdf)
    async with sessions() as session:
        await health.beat(session, "worker", {"state": "crawling"})
    http = client()
    html = http.get("/").text
    assert 'data-poll="/sync"' in html and "<noscript><meta" in html
    assert 'data-poll="/sync"' in http.get("/sync").text
    async with sessions() as session:
        await health.beat(session, "worker", {"state": "idle"})
    fragment = http.get("/sync").text
    assert 'id="job"' in fragment and "Last sync" in fragment and "data-poll" not in fragment


async def test_sheet_without_deadline_finishes_after_the_limit(sessions, client, data_dir, pdf):
    await populate(sessions, data_dir, pdf)
    async with sessions() as session:
        old = dt.datetime.now(TZ) - dt.timedelta(days=10)
        await session.execute(update(Item).where(Item.number == 3).values(created_at=old))
        await session.commit()
    assert "<b>Sheet 3</b>" in client().get("/").text
    http = client(open_sheet_max_age_days=9)
    assert "<b>Sheet 3</b>" not in http.get("/").text
    assert "OS Sheet 3, No date, Finished" in http.get("/semester").text


async def test_overview_nothing_open(sessions, client, data_dir, pdf):
    (data_dir / "os").mkdir()
    (data_dir / "os" / "Skript.pdf").write_bytes(pdf(["Kapitel 1"]))
    await a_module(sessions)
    async with sessions() as session:
        await index_files(session, data_dir)
        await extract_pending(session, data_dir)
        session.add(
            Event(source="crawler", action="crawl", data={"status": "ok", "download_ok": True})
        )
        await session.commit()
    html = client().get("/").text
    assert "<h1>Nothing open</h1>" in html and 'class="owl sleep"' in html
    assert "No sheets yet" in html and "<progress" not in html


async def test_sync_without_modules_is_refused(sessions, client):
    response = post(client(), "/crawl")
    assert response.status_code == 400 and "<h1>Not possible</h1>" in response.text
    assert "There are no modules, so there is nothing to sync" in response.text
    async with sessions() as session:
        assert await jobs.latest_jobs(session) == []


async def test_a_failed_sync(sessions, client):
    await a_module(sessions)
    async with sessions() as session:
        await health.beat(session, "worker", {"state": "idle"})
        session.add(
            Event(source="crawler", action="crawl", data={"status": "failed", "download_ok": False})
        )
        await session.commit()
    http = client()
    html = http.get("/").text
    assert "ILIAS rejected the login or could not be reached." in html
    assert '<a class="b go" href="/ilias">Check login</a>' in html
    assert '<span class="g">ILIAS</span><span class="red">Check login</span>' in (
        http.get("/settings").text
    )
    # a login test that succeeded since then clears it
    async with sessions() as session:
        now = dt.datetime.now(dt.UTC)
        session.add(Job(kind="test_login", state=JobState.DONE, finished_at=now))
        await session.commit()
    assert '<span class="dim">Login saved</span>' in http.get("/settings").text
    # the header of the other pages says it too
    assert '<button class="sync num red" type="submit"' in http.get("/modules").text


async def test_header_shows_the_last_sync(sessions, client, data_dir, pdf):
    http = client()
    assert 'class="sync num' not in http.get("/modules").text  # nothing to sync yet
    await populate(sessions, data_dir, pdf)
    assert re.search(r'aria-label="Synced \d\d:\d\d, sync now">', http.get("/modules").text)
    assert 'class="sync num' not in http.get("/").text  # the overview shows it itself


async def test_sync_now(sessions, client):
    await a_module(sessions)
    http = client()
    response = post(http, "/crawl")
    assert response.status_code == 303 and response.headers["location"] == "/"
    async with sessions() as session:
        (job,) = await jobs.latest_jobs(session)
    assert job.kind == "crawl" and job.state == JobState.QUEUED
    assert [e.action for e in await web_events(sessions)] == ["job_requested"]

    def button(html: str) -> str:
        found = re.search(r'<button class="b"( type="submit"[^>]*)>.*?</button>', html, re.S)
        assert found, html
        return found.group(1)

    html = http.get("/").text
    assert f'data-poll="/jobs/{job.id}"' in html and "disabled" in button(html)
    assert '<noscript><meta http-equiv="refresh" content="4; url=/">' in html
    assert re.search(r'class="sync num"[^>]* disabled>Sync requested', http.get("/modules").text)
    assert post(http, "/crawl").status_code == 303  # a double click queues one job
    async with sessions() as session:
        assert len(await jobs.latest_jobs(session)) == 1

    async def set_job(**values) -> str:
        if values:
            async with sessions() as session:
                await session.execute(update(Job).where(Job.id == job.id).values(**values))
                await session.commit()
        fragment = http.get(f"/jobs/{job.id}")
        assert fragment.status_code == 200
        return fragment.text

    assert "Sync requested: waiting for the worker" in await set_job()
    # still queued after 10 minutes: the worker doesn't take it; polling stops
    stuck = await set_job(requested_at=dt.datetime.now(dt.UTC) - dt.timedelta(minutes=11))
    assert "The worker does not respond" in stuck and "data-poll" not in stuck
    page = http.get("/").text
    assert "noscript" not in page and "The worker does not respond" in page
    assert "disabled" in button(page)
    async with sessions() as session:
        await health.beat(session, "worker", {"state": "crawling"})
    running = await set_job(state=JobState.RUNNING, progress="download")
    assert "Syncing: downloading" in running and "data-poll" in running
    done = await set_job(
        state=JobState.DONE,
        finished_at=dt.datetime.now(dt.UTC),
        progress=None,
        result={"status": "ok", "note": "no_credentials"},
    )
    assert "Sync finished. Nothing was downloaded: there is no ILIAS login." in done
    assert "data-poll" not in done
    failed = await set_job(state=JobState.FAILED, error="The worker stopped.")
    assert "Sync failed: The worker stopped." in failed
    page = http.get("/").text  # shown for an hour after it ended
    assert "Sync failed: The worker stopped." in page and "disabled" not in button(page)
    await set_job(finished_at=dt.datetime.now(dt.UTC) - dt.timedelta(hours=2))
    assert "Sync failed" not in http.get("/").text

    assert http.get("/jobs/999").status_code == 404
    assert http.get("/jobs/abc").status_code == 404
    assert http.get(f"/jobs/{2**31}").status_code == 404  # not a 500 from the driver


async def test_crawl_now_when_the_job_cannot_be_queued(sessions, client, monkeypatch):
    async def refuse(*_args, **_kwargs):
        raise jobs.JobError("could not queue a crawl job")

    await a_module(sessions)
    monkeypatch.setattr(jobs, "request_job", refuse)
    response = post(client(), "/crawl")
    assert response.status_code == 503
    assert "The sync could not be requested" in response.text


# --- CSRF --------------------------------------------------------------------------


async def test_csrf_rejections(sessions, client):
    http = client()
    good = token(http)
    cases: list[tuple[dict[str, str], dict[str, str]]] = [
        ({}, {"Origin": ORIGIN}),  # no token
        ({FIELD: "0" * 64}, {"Origin": ORIGIN}),  # wrong token
        ({FIELD: good}, {"Origin": "http://evil.example"}),  # cross-site
        ({FIELD: good}, {"Origin": "null"}),
        ({FIELD: good}, {}),  # neither Origin nor Referer
        ({FIELD: good}, {"Referer": "http://evil.example/form"}),
    ]
    for data, headers in cases:
        response = http.post("/crawl", data=data, headers=headers)
        assert response.status_code == 403, (data, headers)
        assert "security check" in response.text
    # a token of another process (restart) or for another cookie doesn't fit
    other = client()
    assert other.post("/crawl", data={FIELD: good}, headers={"Origin": ORIGIN}).status_code == 403
    http.cookies.delete(COOKIE)
    assert http.post("/crawl", data={FIELD: good}, headers={"Origin": ORIGIN}).status_code == 403
    async with sessions() as session:
        assert await jobs.latest_jobs(session) == []
    for path in ("/modules", "/settings", "/modules/os/delete"):
        assert http.post(path, data={}).status_code == 403, path


async def test_csrf_accepts_referer_and_forwarded_host(sessions, client):
    await a_module(sessions)
    http = client()
    assert post(http, "/crawl", headers={"Origin": ""}).status_code == 403
    with_referer = http.post("/crawl", data={FIELD: token(http)}, headers={"Referer": f"{ORIGIN}/"})
    assert with_referer.status_code == 303
    # behind a proxy that rewrites Host, the original host is in X-Forwarded-Host
    proxied = http.post(
        "/crawl",
        data={FIELD: token(http)},
        headers={"Origin": "https://umbrel.local", "X-Forwarded-Host": "umbrel.local"},
    )
    assert proxied.status_code == 303


# --- modules -----------------------------------------------------------------------


async def test_modules_list_and_add(sessions, client):
    http = client()
    assert "No modules yet" in http.get("/modules").text
    response = post(
        http,
        "/modules",
        {
            "key": "os",
            "name": "  Betriebs   systeme ",
            "refs": "https://ilias.studium.kit.edu/ilias.php?baseClass=x&ref_id=2876543, 2876544",
        },
        page="/modules/new",
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/modules?done=module_added&key=os"
    async with sessions() as session:
        module = await session.scalar(select(Module))
    assert module is not None
    assert (module.key, module.name, module.ilias_refs) == (
        "os",
        "Betriebs systeme",
        [2876543, 2876544],
    )
    (event,) = await web_events(sessions)
    assert event.action == "module_added" and event.entity_id == "os"

    html = http.get("/modules?done=module_added&key=os").text
    assert "os added" in html and "Betriebs systeme" in html and "Waiting for sync" in html
    assert 'href="/modules/os/delete"' in html

    goto = post(
        http, "/modules", {"key": "la", "refs": "goto.php?target=crs_77"}, page="/modules/new"
    )
    assert goto.status_code == 303
    async with sessions() as session:
        la = await session.scalar(select(Module).where(Module.key == "la"))
    assert la is not None and la.ilias_refs == [77] and la.name == "la"


async def test_module_input_is_forgiving(sessions, client):
    """Keys are shown in capitals, so they are typed like that; ILIAS has short links."""
    http = client()
    refs = "https://ilias.example/goto.php/crs/2801101 https://ilias.example/goto.php?target=crs_7"
    assert post(http, "/modules", {"key": "OS", "refs": refs}).status_code == 303
    async with sessions() as session:
        (module,) = await session.scalars(select(Module))
    assert (module.key, module.ilias_refs) == ("os", [2801101, 7])


@pytest.mark.parametrize(
    ("form", "field", "text"),
    [
        ({"key": "", "refs": "1"}, "key", "Enter a short name"),
        ({"key": "Os!", "refs": "1"}, "key", "Only lowercase letters"),
        ({"key": "os", "refs": ""}, "refs", "Enter at least one course link"),
        ({"key": "os", "refs": "12, abc"}, "refs", "“abc” is not an ILIAS course link"),
        ({"key": "os", "refs": "0"}, "refs", "“0” is not an ILIAS course link"),
        ({"key": "os", "refs": " ".join(["1"] * 21)}, "refs", "At most 20"),
        ({"key": "os", "name": "x" * 201, "refs": "1"}, "name", "At most 200 characters"),
        ({"key": "dup", "refs": "1"}, "key", "“dup” exists already"),
    ],
)
async def test_module_validation_errors(sessions, client, form, field, text):
    async with sessions() as session:
        await add_module(session, "dup", [5])
    http = client()
    response = post(http, "/modules", form, page="/modules/new")
    assert response.status_code == 400
    assert f'id="{field}-error" class="error">{text}' in response.text
    assert f'id="{field}" name="{field}"' in response.text
    assert 'aria-invalid="true"' in response.text
    if form.get("refs"):
        assert f'value="{form["refs"]}"' in response.text  # the input is kept
    async with sessions() as session:
        assert [m.key for m in await session.scalars(select(Module))] == ["dup"]


async def test_delete_module_with_confirmation(sessions, client, data_dir, pdf):
    await populate(sessions, data_dir, pdf)
    http = client()
    page = http.get("/modules/os/delete")
    assert page.status_code == 200
    html = page.text
    assert "<h1>Delete Betriebssysteme?</h1>" in html
    assert "Removes 7 files, 3 sheets" in html
    assert f"<code>{data_dir.resolve() / 'os'}</code>" in html
    assert "athena is syncing" not in html

    assert 'name="confirm" value="os"' in html
    for confirm in ({}, {"confirm": ""}, {"confirm": "la"}):  # not from the confirmation
        refused = post(http, "/modules/os/delete", confirm, page="/modules/os/delete")
        assert refused.status_code == 400 and "Not confirmed" in refused.text
    assert (data_dir / "os").is_dir()
    async with sessions() as session:
        assert await session.scalar(select(Module.key)) == "os"

    confirmed = {"confirm": "os"}
    response = post(http, "/modules/os/delete", confirmed, page="/modules/os/delete")
    assert response.status_code == 303
    assert response.headers["location"] == "/modules?done=module_removed&key=os"
    assert not (data_dir / "os").exists()
    async with sessions() as session:
        assert await session.scalar(select(Module)) is None
        assert await session.scalar(select(File)) is None
    (event,) = [e for e in await web_events(sessions) if e.action == "module_removed"]
    assert event.data["files"] == 7 and event.data["sheets"] == 3
    assert "os deleted" in http.get("/modules?done=module_removed&key=os").text

    assert http.get("/modules/os/delete").status_code == 404
    gone = http.post("/modules/os/delete", data={FIELD: token(http)}, headers={"Origin": ORIGIN})
    assert gone.status_code == 404
    assert http.get("/modules/Not-A-Key/delete").status_code == 404


async def test_delete_warns_while_crawling_and_refuses_a_symlink(sessions, client, data_dir):
    async with sessions() as session:
        await add_module(session, "os", [1])
        await health.beat(session, "worker", {"state": "crawling"})
    http = client()
    assert "athena is syncing" in http.get("/modules/os/delete").text

    (data_dir.parent / "elsewhere").mkdir()
    (data_dir / "os").symlink_to(data_dir.parent / "elsewhere")
    page = http.get("/modules/os/delete")
    assert page.status_code == 400 and "symlink" in page.text
    assert "Delete</button>" not in page.text
    response = post(http, "/modules/os/delete", {"confirm": "os"}, page="/modules")
    assert response.status_code == 303 and response.headers["location"] == "/modules/os/delete"
    assert (data_dir.parent / "elsewhere").is_dir()
    async with sessions() as session:
        assert await session.scalar(select(Module.key)) == "os"


async def test_left_over_folders_are_reported(sessions, client, data_dir, monkeypatch):
    from athena import modules

    async with sessions() as session:
        await add_module(session, "os", [1])
    (data_dir / "os").mkdir()
    monkeypatch.setattr(modules.shutil, "rmtree", lambda *a, **kw: None)
    response = post(client(), "/modules/os/delete", {"confirm": "os"}, page="/modules")
    assert response.headers["location"] == "/modules?done=module_removed_left_over&key=os"


# --- semester ----------------------------------------------------------------------


async def test_semester(sessions, client, data_dir, pdf):
    await populate(sessions, data_dir, pdf)
    first, second = await sheet_id(sessions, 1), await sheet_id(sessions, 2)
    http = client()
    html = http.get("/semester").text
    # the next deadline is selected
    assert '<p class="n" data-show="title">OS Sheet 2</p>' in html
    assert re.search(rf'href="/semester\?sheet={second}"[^>]*aria-current="true"', html)
    assert 'aria-label="OS Sheet 1, No date, Finished"' in html  # handed in, without a deadline
    assert "Betriebssysteme<small" in html and "1 of 3</small>" in html
    # weeks, "No date"; the number of columns is a class (no inline styles)
    columns = html.count('class="wk num')
    assert f'<div class="map w{columns}">' in html and "style=" not in html
    assert "<form" not in html.split("<main>")[1]  # nothing to mark

    html = http.get(f"/semester?sheet={first}").text
    assert '<p class="n" data-show="title">OS Sheet 1</p>' in html
    for unknown in ("99999", "abc", ""):
        assert "OS Sheet 2</p>" in http.get(f"/semester?sheet={unknown}").text


async def test_semester_without_sheets_and_the_old_address(client):
    http = client()
    assert "No sheets yet" in http.get("/semester").text
    old = http.get("/sheets", follow_redirects=False)  # a bookmark
    assert old.status_code == 301 and old.headers["location"] == "/semester"


# --- documents ---------------------------------------------------------------------


async def test_unreadable_files(sessions, client, data_dir, pdf):
    http = client()
    assert "/unreadable" not in http.get("/settings").text
    assert "Every document has text" in http.get("/unreadable").text
    await populate(sessions, data_dir, pdf)
    assert '<a class="link" href="/unreadable">2</a>' in http.get("/settings").text
    html = http.get("/unreadable").text
    assert "No text (scanned): 1" in html and ">os/Scan.pdf</a>" in html
    assert "Not readable: 1" in html and ">os/Kaputt.pdf</a>" in html
    assert "os/Blatt01.pdf" not in html


# --- settings ----------------------------------------------------------------------


async def test_settings_save(sessions, client, env):
    http = client()
    html = http.get("/settings").text
    assert '<option value="180" selected>Every 3 hours</option>' in html
    assert 'name="videos">' in html  # not checked
    assert "Not seen yet" in html and "Not set up" in html  # worker, backup
    assert "Set in the Compose file" not in html

    response = post(http, "/settings", {"interval": "45", "videos": "on"}, page="/settings")
    assert response.status_code == 303
    assert response.headers["location"] == "/settings?done=settings_saved"
    assert env_file.read(env)["ATHENA_CRAWL_INTERVAL_MINUTES"] == "45"
    assert env_file.read(env)["ATHENA_CRAWL_VIDEOS"] == "true"
    (event,) = await web_events(sessions)
    assert event.action == "config_changed"
    assert event.data["values"] == {
        "ATHENA_CRAWL_INTERVAL_MINUTES": "45",
        "ATHENA_CRAWL_VIDEOS": "true",
    }
    html = http.get("/settings?done=settings_saved").text
    assert "Saved" in html and "checked" in html
    assert '<option value="45" selected>Every 45 min</option>' in html  # not one of the presets

    unchanged = post(http, "/settings", {"interval": "45", "videos": "on"}, page="/settings")
    assert unchanged.headers["location"] == "/settings?done=settings_unchanged"
    off = post(http, "/settings", {"interval": "45"}, page="/settings")  # unchecked
    assert off.status_code == 303 and env_file.read(env)["ATHENA_CRAWL_VIDEOS"] == "false"
    assert len(await web_events(sessions)) == 2


@pytest.mark.parametrize(
    ("interval", "text"),
    [("abc", "whole minutes"), ("-5", "Between 0 (off) and 10080"), ("99999", "Between 0")],
)
async def test_settings_validation(sessions, client, env, interval, text):
    http = client()
    response = post(http, "/settings", {"interval": interval}, page="/settings")
    assert response.status_code == 400
    assert 'id="interval-error" class="error">' in response.text and text in response.text
    assert "ATHENA_CRAWL_INTERVAL_MINUTES" not in env_file.read(env)
    assert await web_events(sessions) == []


async def test_settings_fixed_in_compose(sessions, client, env, monkeypatch):
    monkeypatch.setenv("ATHENA_CRAWL_INTERVAL_MINUTES", "60")
    monkeypatch.setenv("ATHENA_MCP_TOKEN", "compose-token-0123456789abcdefghijkl")
    async with sessions() as session:
        await health.beat(session, "worker", {"crawl_interval_minutes": 60})
    http = client()
    html = http.get("/settings").text
    assert "Set in the Compose file" in html
    assert "<dt>Sync interval<br><code>ATHENA_CRAWL_INTERVAL_MINUTES" in html and "60 min" in html
    assert "<dt>Connector token<br><code>ATHENA_MCP_TOKEN</code></dt><dd>set</dd>" in html
    assert "compose-token" not in html
    assert re.search(r'name="interval"[^>]* disabled>', html)

    # the fixed key is left alone, the other one is saved
    response = post(http, "/settings", {"interval": "5", "videos": "on"}, page="/settings")
    assert response.status_code == 303
    assert env_file.read(env).get("ATHENA_CRAWL_INTERVAL_MINUTES") is None
    assert env_file.read(env)["ATHENA_CRAWL_VIDEOS"] == "true"


async def test_settings_interval_out_of_range_by_hand(sessions, client, env):
    """An interval outside the form's range, written into the env file by hand, doesn't
    block the videos toggle: the interval is validated only when it changes."""
    env_file.update({"ATHENA_CRAWL_INTERVAL_MINUTES": "20000"}, env, allowed=live_config.LIVE_KEYS)
    http = client()
    assert '<option value="20000" selected>' in http.get("/settings").text
    response = post(http, "/settings", {"interval": "20000", "videos": "on"}, page="/settings")
    assert response.status_code == 303
    assert env_file.read(env)["ATHENA_CRAWL_VIDEOS"] == "true"
    assert env_file.read(env)["ATHENA_CRAWL_INTERVAL_MINUTES"] == "20000"
    changed = post(http, "/settings", {"interval": "20001", "videos": "on"}, page="/settings")
    assert changed.status_code == 400 and "Between 0 (off) and 10080" in changed.text


async def test_settings_without_env_file(sessions, client, monkeypatch):
    monkeypatch.delenv("ATHENA_ENV_FILE")
    http = client()
    html = http.get("/settings").text
    assert "There is no settings file" in html
    assert re.search(r'name="interval" disabled>', html)
    response = post(http, "/settings", {"interval": "30"}, page="/settings")
    assert response.status_code == 400 and "Not saved" in response.text
    assert await web_events(sessions) == []


async def test_settings_config_error_and_unreadable_settings(client, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise live_config.ConfigError("ATHENA_CRAWL_VIDEOS: invalid value")

    monkeypatch.setattr(live_config, "save", refuse)
    http = client()
    response = post(http, "/settings", {"interval": "30"}, page="/settings")
    assert response.status_code == 400
    assert "Not saved: ATHENA_CRAWL_VIDEOS: invalid value" in response.text

    def broken() -> Settings:
        raise ValueError(SECRET)  # a validation message can quote a value

    http = client(load_settings=broken)
    page = http.get("/settings")
    assert page.status_code == 200 and "can&#39;t be read" in page.text
    # nothing invented: ILIAS, Claude, the interval and the next sync are unknown
    assert page.text.count("Not set up") == 1  # the backup
    assert page.text.count(">Unknown</") == 4
    assert re.search(r'<select class="sel" id="interval"[^>]* disabled>', page.text)
    assert "a value that is not valid" in http.get("/").text
    assert SECRET not in page.text
    response = post(http, "/settings", {"interval": "30"}, page="/settings")
    assert response.status_code == 400 and SECRET not in response.text


# --- cross-cutting ------------------------------------------------------------------


async def test_no_secret_on_any_page(sessions, client, data_dir, pdf):
    await populate(sessions, data_dir, pdf)
    http = client()
    for path in ("/", "/semester", "/modules", "/modules/os/delete", "/unreadable", "/settings"):
        page = http.get(path)
        assert page.status_code == 200, path
        assert SECRET not in page.text and TOKEN not in page.text, path
        assert 'aria-current="page"' in page.text, path


async def test_messages_are_fixed_texts(client):
    http = client()
    html = http.get("/modules", params={"done": "module_added", "key": "<script>x"}).text
    assert '<p class="toast ok" role="status"> added</p>' in html and "<script>x" not in html
    assert 'class="toast' not in http.get("/modules?done=gibtsnicht").text


async def test_errors_static_and_health(client):
    http = client()
    missing = http.get("/gibtsnicht")
    assert missing.status_code == 404 and "Not found" in missing.text
    wrong_method = http.get("/crawl")
    assert wrong_method.status_code == 405 and "Error 405" in wrong_method.text
    css = http.get("/static/app.css")
    assert css.status_code == 200 and "--sky" in css.text
    assert "data-poll" in http.get("/static/app.js").text
    # an icon of its own: browsers don't ask for /favicon.ico (a 404 in the console)
    assert '<link rel="icon" href="/static/favicon.svg' in http.get("/").text
    # the typeface comes from athena itself, together with its licence
    assert "url(outfit.woff2)" in css.text and "http" not in css.text.split("}")[0]
    font = http.get("/static/outfit.woff2")
    assert font.status_code == 200 and font.content[:4] == b"wOF2"
    assert "SIL OPEN FONT LICENSE" in http.get("/static/outfit-OFL.txt").text
    icon = http.get("/static/favicon.svg")
    assert icon.status_code == 200 and icon.headers["content-type"] == "image/svg+xml"
    assert http.get("/health").json() == {"status": "ok"}


async def test_files_inside_the_data_dir_only(sessions, client, data_dir, pdf):
    (data_dir / "os").mkdir()
    (data_dir / "os" / "VL01.pdf").write_bytes(pdf(["Seitentabellen"]))
    (data_dir / "os" / "page.html").write_text("<script>alert(1)</script>")
    (data_dir.parent / "secret.pdf").write_bytes(pdf(["geheim"]))
    async with sessions() as session:
        await add_module(session, "os", [1])
        await index_files(session, data_dir)
        outside = File(path="../secret.pdf", sha256="x" * 64, size_bytes=1)
        missing = File(path="os/gone.pdf", sha256="y" * 64, size_bytes=1)
        session.add_all([outside, missing])
        await session.commit()
        lecture = await session.scalar(select(File).where(File.path == "os/VL01.pdf"))
        page = await session.scalar(select(File).where(File.path == "os/page.html"))
    assert lecture is not None and page is not None
    http = client()
    response = http.get(f"/files/{lecture.id}")
    assert response.status_code == 200 and response.content.startswith(b"%PDF")
    assert response.headers["content-disposition"].startswith("inline")
    assert http.get(f"/files/{page.id}").headers["content-disposition"].startswith("attachment")
    for file_id in (outside.id, missing.id, 999, "abc", 2**31, 10**12, 10**30):
        assert http.get(f"/files/{file_id}").status_code == 404
