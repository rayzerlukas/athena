"""The admin web app (`athena.webapp`, #88): every page and form, with Starlette's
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


def token(http: TestClient, path: str = "/") -> str:
    page = http.get(path)
    match = re.search(rf'name="{FIELD}" value="([0-9a-f]+)"', page.text)
    assert match, page.text
    return match.group(1)


def post(
    http: TestClient,
    path: str,
    data: dict[str, str] | None = None,
    *,
    page: str = "/",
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


async def test_dashboard(sessions, client, data_dir, pdf):
    await populate(sessions, data_dir, pdf)
    page = client().get("/")
    assert page.status_code == 200
    html = page.text
    assert "Alles in Ordnung" in html and 'role="alert"' not in html
    assert "<b>Betriebssysteme</b> Blatt 2" in html and "(in 3 Tagen)" in html
    assert "<b>Betriebssysteme</b> Blatt 3" in html and "Abgabe unbekannt" in html
    assert "Blatt 1</span>" not in html  # submitted in ILIAS
    assert "Letzter Crawl" in html and '<span class="ok">ok</span>' in html
    assert "1 neue, 0 geänderte Dateien" in html and "os/Blatt02.pdf" in html
    assert "<b>1</b> ohne Text" in html and "os/Scan.pdf" in html
    assert "1</b> mit Extraktionsfehler" in html and "os/Kaputt.pdf" in html
    assert 'Worker</span><span><span class="ok">läuft</span>' in html
    assert 'Backup</span><span><span class="muted">nicht eingerichtet' in html
    assert "Version dev" in html
    assert "<script>" not in html  # scripts only from /static (CSP)
    assert "script-src 'self'" in page.headers["content-security-policy"]
    assert page.headers["x-content-type-options"] == "nosniff"
    assert COOKIE in page.cookies


async def test_dashboard_empty_database(client):
    """First start: nothing set up, nothing crawled. Nothing says all is fine (green),
    and "Jetzt crawlen" is disabled until there is a module."""
    html = client().get("/").text
    assert '<p class="muted">Noch keine Blätter: Es sind keine Module angelegt.</p>' in html
    assert "Noch kein Crawl aufgezeichnet" in html
    assert '<p class="muted">Noch keine Dokumente.' in html
    assert "Keine offenen Blätter" not in html and "Alle Dokumente haben Text" not in html
    assert (
        '<button type="submit" aria-describedby="crawl-hint" disabled>Jetzt crawlen</button>'
        in html
    )
    assert (
        '<p id="crawl-hint" class="muted small">Erst <a href="/modules">Module anlegen</a>' in html
    )
    assert "Worker läuft nicht" in html  # no heartbeat yet


async def test_dashboard_with_modules_before_the_first_crawl(sessions, client, env):
    await a_module(sessions)
    env_file.update(
        dict.fromkeys(("ATHENA_ILIAS_USERNAME", "ATHENA_ILIAS_PASSWORD")),
        env,
        allowed=live_config.LIVE_KEYS,
    )
    html = client().get("/").text
    assert '<p class="muted">Noch keine Blätter: Es gab noch keinen Crawl.</p>' in html
    assert '<button type="submit">Jetzt crawlen</button>' in html
    # without a login a crawl still indexes the files already there: allowed, with a hint
    assert 'Ohne <a href="/ilias">ILIAS-Login</a> lädt ein Crawl nichts herunter' in html


async def test_dashboard_all_fine_after_a_crawl(sessions, client, data_dir, pdf):
    """Module, login, a crawl, a document with text, no open sheet: now green."""
    (data_dir / "os").mkdir()
    (data_dir / "os" / "Skript.pdf").write_bytes(pdf(["Kapitel 1"]))
    await a_module(sessions)
    async with sessions() as session:
        await index_files(session, data_dir)
        await extract_pending(session, data_dir)
        session.add(Event(source="crawler", action="crawl", data={"status": "ok"}))
        await session.commit()
    html = client().get("/").text
    assert '<p class="ok">Keine offenen Blätter.</p>' in html
    assert '<p class="ok">Alle Dokumente haben Text.</p>' in html
    assert '<button type="submit">Jetzt crawlen</button>' in html
    assert 'Ohne <a href="/ilias">ILIAS-Login</a>' not in html  # credentials are set
    assert 'id="crawl-hint"' not in html


async def test_crawl_now_without_modules_is_refused(sessions, client):
    response = post(client(), "/crawl")
    assert response.status_code == 400 and "<h1>Nicht möglich</h1>" in response.text
    assert "Es sind keine Module angelegt, also gibt es nichts zu crawlen" in response.text
    async with sessions() as session:
        assert await jobs.latest_jobs(session) == []


async def test_dashboard_banner_for_a_failed_crawl(sessions, client):
    async with sessions() as session:
        await health.beat(session, "worker", {"state": "idle"})
        session.add(
            Event(source="crawler", action="crawl", data={"status": "failed", "download_ok": False})
        )
        await session.commit()
    html = client().get("/").text
    assert 'role="alert"' in html and "Letzter Crawl fehlgeschlagen" in html
    assert "konnte nichts aus ILIAS herunterladen" in html
    assert "ILIAS-Download fehlgeschlagen" in html


async def test_crawl_now(sessions, client):
    await a_module(sessions)
    http = client()
    response = post(http, "/crawl")
    assert response.status_code == 303
    assert response.headers["location"] == "/?done=crawl_requested"
    async with sessions() as session:
        (job,) = await jobs.latest_jobs(session)
    assert job.kind == "crawl" and job.state == JobState.QUEUED
    assert [e.action for e in await web_events(sessions)] == ["job_requested"]

    html = http.get("/?done=crawl_requested").text
    assert "Crawl angefordert. Der Worker beginnt" in html
    assert f'data-poll="/jobs/{job.id}"' in html
    assert '<button type="submit" disabled>Jetzt crawlen</button>' in html
    assert '<noscript><meta http-equiv="refresh" content="4; url=/">' in html  # no ?done=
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

    assert "wartet auf den Worker" in await set_job()
    # still queued after 10 minutes: the worker doesn't take it; polling stops
    stuck = await set_job(requested_at=dt.datetime.now(dt.UTC) - dt.timedelta(minutes=11))
    assert "Der Worker nimmt den Auftrag nicht an. Läuft er?" in stuck
    assert "data-poll" not in stuck and "spinner" not in stuck
    page = http.get("/").text
    assert "noscript" not in page and "Läuft er?" in page
    assert '<button type="submit" disabled>Jetzt crawlen</button>' in page
    running = await set_job(state=JobState.RUNNING, progress="download")
    assert "Crawl läuft</strong>: Download aus ILIAS" in running and "data-poll" in running
    done = await set_job(
        state=JobState.DONE,
        finished_at=dt.datetime.now(dt.UTC),
        progress=None,
        result={"status": "ok", "added_count": 2, "note": "no_credentials"},
    )
    assert "Crawl abgeschlossen" in done and "2 neue" in done and "data-poll" not in done
    assert "Ohne ILIAS-Login wurde nichts heruntergeladen" in done
    failed = await set_job(state=JobState.FAILED, error="ILIAS hat die Anmeldung abgelehnt.")
    assert "Crawl fehlgeschlagen" in failed and "Anmeldung abgelehnt" in failed
    assert "Crawl fehlgeschlagen" in http.get("/").text  # shown for an hour after it ended
    await set_job(finished_at=dt.datetime.now(dt.UTC) - dt.timedelta(hours=2))
    assert 'id="job"' not in http.get("/").text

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
    assert "Der Crawl ließ sich gerade nicht anfordern" in response.text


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
        assert "Sicherheitsprüfung" in response.text
    # a token of another process (restart) or for another cookie doesn't fit
    other = client()
    assert other.post("/crawl", data={FIELD: good}, headers={"Origin": ORIGIN}).status_code == 403
    http.cookies.delete(COOKIE)
    assert http.post("/crawl", data={FIELD: good}, headers={"Origin": ORIGIN}).status_code == 403
    async with sessions() as session:
        assert await jobs.latest_jobs(session) == []
    for path in ("/modules", "/settings", "/sheets/1", "/modules/os/delete"):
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
    assert "Noch keine Module" in http.get("/modules").text
    response = post(
        http,
        "/modules",
        {
            "key": "os",
            "name": "  Betriebs   systeme ",
            "refs": "https://ilias.studium.kit.edu/ilias.php?baseClass=x&ref_id=2876543, 2876544",
        },
        page="/modules",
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
    assert "Modul os angelegt" in html
    assert "ILIAS 2876543, 2876544 · 0 Dateien · 0 Blätter" in html
    assert 'href="/modules/os/delete"' in html

    goto = post(http, "/modules", {"key": "la", "refs": "goto.php?target=crs_77"}, page="/modules")
    assert goto.status_code == 303
    async with sessions() as session:
        la = await session.scalar(select(Module).where(Module.key == "la"))
    assert la is not None and la.ilias_refs == [77] and la.name == "la"


@pytest.mark.parametrize(
    ("form", "field", "text"),
    [
        ({"key": "", "refs": "1"}, "key", "Bitte einen Schlüssel angeben"),
        ({"key": "Os!", "refs": "1"}, "key", "Nur Kleinbuchstaben"),
        ({"key": "os", "refs": ""}, "refs", "Mindestens eine ILIAS-Ref"),
        ({"key": "os", "refs": "12, abc"}, "refs", "„abc“ ist keine ILIAS-Ref"),
        ({"key": "os", "refs": "0"}, "refs", "„0“ ist keine ILIAS-Ref"),
        ({"key": "os", "refs": " ".join(["1"] * 21)}, "refs", "Höchstens 20"),
        ({"key": "os", "name": "x" * 201, "refs": "1"}, "name", "Höchstens 200 Zeichen"),
        ({"key": "dup", "refs": "1"}, "key", "Ein Modul „dup“ gibt es schon"),
    ],
)
async def test_module_validation_errors(sessions, client, form, field, text):
    async with sessions() as session:
        await add_module(session, "dup", [5])
    http = client()
    response = post(http, "/modules", form, page="/modules")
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
    assert "Modul os löschen?" in html
    assert "<b>7</b> Dateien" in html and "<b>3</b> Blättern" in html
    assert f"<code>{data_dir.resolve() / 'os'}</code>" in html
    assert "crawlt gerade" not in html

    assert 'name="confirm" value="os"' in html
    for confirm in ({}, {"confirm": ""}, {"confirm": "la"}):  # not from the confirmation
        refused = post(http, "/modules/os/delete", confirm, page="/modules/os/delete")
        assert refused.status_code == 400 and "nicht bestätigt" in refused.text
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
    assert "Modul os gelöscht" in http.get("/modules?done=module_removed&key=os").text

    assert http.get("/modules/os/delete").status_code == 404
    gone = http.post("/modules/os/delete", data={FIELD: token(http)}, headers={"Origin": ORIGIN})
    assert gone.status_code == 404
    assert http.get("/modules/Not-A-Key/delete").status_code == 404


async def test_delete_warns_while_crawling_and_refuses_a_symlink(sessions, client, data_dir):
    async with sessions() as session:
        await add_module(session, "os", [1])
        await health.beat(session, "worker", {"state": "crawling"})
    http = client()
    assert "Der Worker crawlt gerade" in http.get("/modules/os/delete").text

    (data_dir.parent / "elsewhere").mkdir()
    (data_dir / "os").symlink_to(data_dir.parent / "elsewhere")
    page = http.get("/modules/os/delete")
    assert page.status_code == 400 and "symlink" in page.text
    assert "Endgültig löschen" not in page.text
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


# --- sheets ------------------------------------------------------------------------


async def test_sheets_page_and_manual_marks(sessions, client, data_dir, pdf):
    await populate(sessions, data_dir, pdf)
    first, second = await sheet_id(sessions, 1), await sheet_id(sessions, 2)
    http = client()
    html = http.get("/sheets").text
    assert "Betriebssysteme" in html
    assert re.search(rf'id="sheet-{first}">.*?in ILIAS abgegeben.*?</li>', html, re.S)
    assert f'action="/sheets/{first}"' not in html  # nothing to mark: ILIAS wins
    assert f'action="/sheets/{second}"' in html and "offen" in html
    assert 'aria-label="Blatt 2 als abgegeben markieren">Als abgegeben markieren</button>' in html
    assert re.search(r"<b>Blatt 3</b> <span[^>]*>· Abgabe unbekannt</span>", html)

    response = post(http, f"/sheets/{second}", {"submitted": "1"}, page="/sheets")
    assert response.status_code == 303
    assert response.headers["location"] == f"/sheets#sheet-{second}"
    html = http.get("/sheets").text
    assert "abgegeben (manuell)" in html and ">Als nicht abgegeben markieren</button>" in html
    assert "Blatt 2" not in http.get("/").text  # no longer open

    assert post(http, f"/sheets/{second}", {"submitted": "0"}, page="/sheets").status_code == 303
    async with sessions() as session:
        sheet = await session.get(Item, second)
        assert sheet is not None and sheet.submitted is False
    marks = [e.data for e in await web_events(sessions) if e.action == "sheet_marked"]
    assert marks == [
        {"sheet": "os#2", "submitted": True},
        {"sheet": "os#2", "submitted": False},
    ]


async def test_sheet_mark_errors(sessions, client, data_dir, pdf):
    await populate(sessions, data_dir, pdf)
    first = await sheet_id(sessions, 1)
    http = client()
    refused = post(http, f"/sheets/{first}", {"submitted": "0"}, page="/sheets")
    assert refused.status_code == 400
    assert "Für dieses Blatt liegt in ILIAS eine Abgabe vor" in refused.text
    invalid = post(http, f"/sheets/{first}", {"submitted": "vielleicht"}, page="/sheets")
    assert invalid.status_code == 400 and "Ungültige Angabe" in invalid.text
    unknown = post(http, "/sheets/99999", {"submitted": "1"}, page="/sheets")
    assert unknown.status_code == 400 and "Dieses Blatt gibt es nicht" in unknown.text
    assert post(http, "/sheets/abc", {"submitted": "1"}, page="/sheets").status_code == 404
    too_large = post(http, f"/sheets/{2**31}", {"submitted": "1"}, page="/sheets")
    assert too_large.status_code == 400 and "Dieses Blatt gibt es nicht" in too_large.text
    assert [e for e in await web_events(sessions) if e.action == "sheet_marked"] == []


async def test_sheets_page_without_sheets(client):
    assert "Noch keine Blätter" in client().get("/sheets").text


# --- settings ----------------------------------------------------------------------


async def test_settings_save(sessions, client, env):
    http = client()
    html = http.get("/settings").text
    assert 'name="interval" type="number"' in html and 'value="180"' in html
    assert 'name="videos">' in html  # not checked
    assert "In Compose festgelegt" not in html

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
    assert "Gespeichert." in html and 'value="45"' in html and "checked" in html

    unchanged = post(http, "/settings", {"interval": "45", "videos": "on"}, page="/settings")
    assert unchanged.headers["location"] == "/settings?done=settings_unchanged"
    off = post(http, "/settings", {"interval": "45"}, page="/settings")  # unchecked
    assert off.status_code == 303 and env_file.read(env)["ATHENA_CRAWL_VIDEOS"] == "false"
    assert len(await web_events(sessions)) == 2


@pytest.mark.parametrize(
    ("interval", "text"),
    [("abc", "ganze Zahl"), ("-5", "Zwischen 0 (aus) und 10080"), ("99999", "Zwischen 0")],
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
    assert "In Compose festgelegt" in html
    assert "Crawl-Intervall <code" in html and "60 min" in html
    assert "Connector-Token <code" in html and "gesetzt" in html
    assert "compose-token" not in html
    assert re.search(r'name="interval"[^>]* disabled>', html)
    assert "Der Worker crawlt derzeit alle 60 min" in html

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
    assert 'value="20000"' in http.get("/settings").text
    response = post(http, "/settings", {"interval": "20000", "videos": "on"}, page="/settings")
    assert response.status_code == 303
    assert env_file.read(env)["ATHENA_CRAWL_VIDEOS"] == "true"
    assert env_file.read(env)["ATHENA_CRAWL_INTERVAL_MINUTES"] == "20000"
    changed = post(http, "/settings", {"interval": "20001", "videos": "on"}, page="/settings")
    assert changed.status_code == 400 and "Zwischen 0 (aus) und 10080" in changed.text


async def test_settings_without_env_file(sessions, client, monkeypatch):
    monkeypatch.delenv("ATHENA_ENV_FILE")
    http = client()
    html = http.get("/settings").text
    assert "keine Einstellungsdatei eingerichtet" in html
    assert '<button type="submit" disabled>Speichern</button>' in html
    response = post(http, "/settings", {"interval": "30"}, page="/settings")
    assert response.status_code == 400 and "Konnte nicht speichern" in response.text
    assert await web_events(sessions) == []


async def test_settings_config_error_and_unreadable_settings(client, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise live_config.ConfigError("ATHENA_CRAWL_VIDEOS: invalid value")

    monkeypatch.setattr(live_config, "save", refuse)
    http = client()
    response = post(http, "/settings", {"interval": "30"}, page="/settings")
    assert response.status_code == 400
    assert "Konnte nicht speichern: ATHENA_CRAWL_VIDEOS: invalid value" in response.text

    def broken() -> Settings:
        raise ValueError(SECRET)  # a validation message can quote a value

    http = client(load_settings=broken)
    page = http.get("/settings")
    assert page.status_code == 200 and "lassen sich nicht lesen" in page.text
    assert SECRET not in page.text
    response = post(http, "/settings", {"interval": "30"}, page="/")
    assert response.status_code == 400 and SECRET not in response.text


# --- cross-cutting ------------------------------------------------------------------


async def test_no_secret_on_any_page(sessions, client, data_dir, pdf):
    await populate(sessions, data_dir, pdf)
    http = client()
    for path in ("/", "/modules", "/modules/os/delete", "/sheets", "/settings"):
        page = http.get(path)
        assert page.status_code == 200, path
        assert SECRET not in page.text and TOKEN not in page.text, path
        assert 'aria-current="page"' in page.text or path.endswith("/delete")


async def test_messages_are_fixed_texts(client):
    http = client()
    html = http.get("/modules", params={"done": "module_added", "key": "<script>x"}).text
    assert "Modul  angelegt" in html and "<script>x" not in html
    assert 'class="message' not in http.get("/modules?done=gibtsnicht").text


async def test_errors_static_and_health(client):
    http = client()
    missing = http.get("/gibtsnicht")
    assert missing.status_code == 404 and "Nicht gefunden" in missing.text
    wrong_method = http.get("/crawl")
    assert wrong_method.status_code == 405 and "Fehler 405" in wrong_method.text
    css = http.get("/static/app.css")
    assert css.status_code == 200 and "prefers-color-scheme: dark" in css.text
    assert "data-poll" in http.get("/static/app.js").text
    # an icon of its own: browsers don't ask for /favicon.ico (a 404 in the console)
    assert '<link rel="icon" href="/static/favicon.svg' in http.get("/").text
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
