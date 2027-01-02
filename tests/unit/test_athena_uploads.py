"""Past exams uploaded in the web app (`athena.uploads`, `athena.webapp.uploads`)."""

import io
import re

import pytest
from conftest import WEB_ORIGIN
from pypdf import PdfReader, PdfWriter
from sqlalchemy import func, select

from athena import health, uploads
from athena.config import Settings
from athena.db.models import DocumentPage, Event, File, Item, Job, JobKind, JobState
from athena.extract import extract_pending
from athena.health import last_crawls
from athena.indexer import index_files
from athena.modules import add_module, remove_module
from athena.webapp.csrf import FIELD
from athena.worker import run_job

PAGE = "/modules/os/exams"
FOLDER = "_uploads/os/Altklausuren"


def csrf(http, page=PAGE) -> str:
    match = re.search(rf'name="{FIELD}" value="([0-9a-f]+)"', http.get(page).text)
    assert match
    return match.group(1)


def send(http, *files: tuple[str, bytes], origin: str = WEB_ORIGIN, token: str | None = None):
    return http.post(
        PAGE,
        data={FIELD: token if token is not None else csrf(http)},
        files=[("files", (name, data, "application/pdf")) for name, data in files],
        headers={"Origin": origin},
    )


async def module(sessions, *keys: str) -> None:
    async with sessions() as session:
        for ref, key in enumerate(keys or ("os",), start=1):
            await add_module(session, key, [ref], key.upper())


async def index(sessions, data_dir) -> None:
    async with sessions() as session:
        await index_files(session, data_dir)
        await extract_pending(session, data_dir)


async def paths(sessions) -> list[str]:
    async with sessions() as session:
        return list((await session.scalars(select(File.path).order_by(File.path))).all())


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        ("OS WS25.PDF", "OS WS25.pdf"),
        ("../../etc/x.pdf", "x.pdf"),
        ("C:\\Users\\me\\Lösung.pdf", "Lösung.pdf"),
        ("..versteckt.pdf", "versteckt.pdf"),
        ("a\x00b\nc.pdf", "a b c.pdf"),
        ("Lo\u0308sung.pdf", "Lösung.pdf"),
    ],
)
def test_safe_name(given, stored):
    assert uploads.safe_name(given) == stored


@pytest.mark.parametrize("name", ["", ".pdf", "...pdf", "x.exe", "pdf", "a" * 250 + ".pdf"])
def test_unusable_names(name):
    with pytest.raises(uploads.UploadError):
        uploads.safe_name(name)


async def test_upload_is_stored_and_read_by_the_worker(sessions, client, data_dir, pdf, env):
    await module(sessions)
    http = client()
    assert "Nothing uploaded yet" in http.get(PAGE).text
    # named like a sheet, which an exam never is
    response = send(http, ("Blatt01.pdf", pdf(["Seitentabelle"])), ("b.pdf", pdf(["Mutex"])))
    assert response.status_code == 303
    assert response.headers["location"] == f"{PAGE}?done=exams_uploaded"
    assert sorted(p.name for p in (data_dir / FOLDER).iterdir()) == ["Blatt01.pdf", "b.pdf"]
    assert not list((data_dir / uploads.TEMP_DIR).iterdir())
    html = http.get(PAGE).text
    assert "2 uploaded" in html
    assert "Waiting to be read" in html

    async with sessions() as session:
        job = (await session.scalars(select(Job))).one()
        assert (job.kind, job.state) == (JobKind.INDEX, JobState.QUEUED)
        event = await session.scalar(select(Event).where(Event.action == "files_uploaded"))
        assert event.data == {"paths": [f"{FOLDER}/Blatt01.pdf", f"{FOLDER}/b.pdf"]}
    settings = Settings(
        database_url=sessions.kw["bind"].url.render_as_string(hide_password=False),
        data_dir=data_dir,
    )
    outcome = await run_job(settings, sessions, job)
    assert outcome.error is None
    assert outcome.result == {"added_count": 2, "extracted_count": 2}
    async with sessions() as session:
        assert await session.scalar(select(func.count(Item.id))) == 0
        assert await session.scalar(select(func.count(DocumentPage.id))) == 2
        assert (await last_crawls(session))[0] is None  # does not count as a sync
    assert http.get(PAGE).text.count("1 page<") == 2


async def test_bad_files_are_refused_and_good_ones_kept(sessions, client, data_dir, pdf):
    await module(sessions)
    (data_dir / "os").mkdir()
    (data_dir / "os" / "ilias.pdf").write_bytes(pdf(["schon da"]))
    await index(sessions, data_dir)
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf(["geheim"]))))
    writer.encrypt("passwort", algorithm="RC4-128")
    locked = io.BytesIO()
    writer.write(locked)

    http = client()
    response = send(
        http,
        ("gut.pdf", pdf(["neu"])),
        ("kopie.pdf", pdf(["neu"])),
        ("aus-ilias.pdf", pdf(["schon da"])),
        ("gut.pdf", pdf(["anderer Inhalt"])),
        ("text.pdf", b"hello"),
        ("kaputt.pdf", b"%PDF-1.4 broken"),
        ("locked.pdf", locked.getvalue()),
        ("x.docx", b"PK"),
    )
    assert response.status_code == 400
    html = response.text
    assert "1 file uploaded" in html
    assert f"kopie.pdf: already there as {FOLDER}/gut.pdf" in html
    assert "aus-ilias.pdf: already there as os/ilias.pdf" in html
    assert "gut.pdf: another file with this name" in html
    assert "text.pdf: not a PDF" in html
    assert "kaputt.pdf: the PDF" in html
    assert "locked.pdf: the PDF is password-protected" in html
    assert "x.docx: only PDF files" in html
    assert [p.name for p in (data_dir / FOLDER).iterdir()] == ["gut.pdf"]
    assert (data_dir / FOLDER / "gut.pdf").read_bytes() == pdf(["neu"])


async def test_limits_and_csrf(sessions, client, data_dir, pdf, monkeypatch):
    await module(sessions)
    http = client()
    good = ("a.pdf", pdf(["x"]))
    assert send(http, good, origin="https://evil.example").status_code == 403
    assert send(http, good, token="0" * 64).status_code == 403
    assert send(http).status_code in (400, 413)  # no file chosen
    chunked = http.post(PAGE, content=iter([b"x"]), headers={"Origin": WEB_ORIGIN})
    assert chunked.status_code == 411
    monkeypatch.setattr(uploads, "MAX_FILE_BYTES", 10)
    assert "larger than" in send(http, good).text
    monkeypatch.setattr("athena.webapp.uploads.MAX_REQUEST_BYTES", 10)
    assert send(http, good).status_code == 413
    assert not (data_dir / FOLDER).exists()
    assert http.get("/modules/nope/exams").status_code == 404


async def test_disk_full(sessions, client, data_dir, pdf, monkeypatch):
    await module(sessions)

    def full(*_):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(uploads, "store", full)
    response = send(client(), ("a.pdf", pdf(["x"])))
    assert response.status_code == 400
    assert "free disk space" in response.text


async def test_delete(sessions, client, data_dir, pdf):
    await module(sessions, "os", "ro")
    (data_dir / "os").mkdir()
    (data_dir / "os" / "ilias.pdf").write_bytes(pdf(["ILIAS"]))
    http = client()
    send(http, ("a.pdf", pdf(["x"])))
    await index(sessions, data_dir)
    async with sessions() as session:
        ids = {f.path: f.id for f in (await session.scalars(select(File))).all()}
    exam = ids[f"{FOLDER}/a.pdf"]

    # only uploads, only through their own module
    for path in (f"{PAGE}/{ids['os/ilias.pdf']}/delete", f"/modules/ro/exams/{exam}/delete"):
        assert http.get(path).status_code == 404
        data, headers = {FIELD: csrf(http)}, {"Origin": WEB_ORIGIN}
        assert http.post(path, data=data, headers=headers).status_code == 404

    url = f"{PAGE}/{exam}/delete"
    data, headers = {FIELD: csrf(http, url)}, {"Origin": WEB_ORIGIN}
    async with sessions() as session:
        await health.beat(session, "worker", {"state": "crawling"})
    assert http.post(url, data=data, headers=headers).status_code == 503
    async with sessions() as session:
        await health.beat(session, "worker", {"state": "idle"})
    response = http.post(url, data=data, headers=headers)
    assert response.headers["location"] == f"{PAGE}?done=exam_deleted"
    assert not (data_dir / FOLDER / "a.pdf").exists()
    assert await paths(sessions) == ["os/ilias.pdf"]


async def test_uploads_survive_deleting_the_module(sessions, data_dir, pdf):
    await module(sessions)
    folder = data_dir / FOLDER
    folder.mkdir(parents=True)
    (folder / "a.pdf").write_bytes(pdf(["x"]))
    (data_dir / "os").mkdir()
    (data_dir / "os" / "VL.pdf").write_bytes(pdf(["y"]))
    await index(sessions, data_dir)
    async with sessions() as session:
        await remove_module(session, "os", data_dir)
    assert await paths(sessions) == []
    assert not (data_dir / "os").exists()
    async with sessions() as session:
        report = await index_files(session, data_dir)
    assert report.unknown_dirs == []  # no warning on every crawl
    await module(sessions)
    await index(sessions, data_dir)
    assert await paths(sessions) == [f"{FOLDER}/a.pdf"]
