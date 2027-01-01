"""`view_page`: a PDF page as an image (`athena.render`, `athena.connector`)."""

import base64
import io

import pytest
from mcp import Client
from PIL import Image
from sqlalchemy import select

from athena.connector.server import build_server
from athena.db.models import File
from athena.extract import extract_pending
from athena.indexer import index_files
from athena.paths import stored_path
from athena.render import LONG_EDGES, RenderError, render_page


def test_renders_the_page_that_was_asked_for(tmp_path, pdf):
    path = tmp_path / "a.pdf"
    path.write_bytes(pdf(["", "Text " * 10]))
    blank, text = render_page(path, 1), render_page(path, 2)
    assert blank.page_count == text.page_count == 2
    image = Image.open(io.BytesIO(text.data))
    assert max(image.size) == LONG_EDGES[0]
    assert (image.format or "").lower() == text.format
    assert image.convert("L").getextrema()[0] < 100  # ink
    assert Image.open(io.BytesIO(blank.data)).convert("L").getextrema()[0] > 250


def test_a_page_too_large_is_rendered_smaller(tmp_path, pdf):
    path = tmp_path / "a.pdf"
    path.write_bytes(pdf(["\n".join("Dichter Text 0123456789" * 3 for _ in range(45))]))
    full = render_page(path, 1)
    small = render_page(path, 1, max_bytes=len(full.data) - 1)
    assert len(small.data) < len(full.data)
    assert max(Image.open(io.BytesIO(small.data)).size) < LONG_EDGES[0]
    with pytest.raises(RenderError, match="too large"):
        render_page(path, 1, max_bytes=10)


def test_errors_are_explained(tmp_path, pdf):
    path = tmp_path / "a.pdf"
    path.write_bytes(pdf(["x"]))
    for page in (0, 2, -1):
        with pytest.raises(RenderError, match="has 1 pages"):
            render_page(path, page)
    path.write_bytes(b"not a pdf")
    with pytest.raises(RenderError, match="cannot be opened"):
        render_page(path, 1)


def test_stored_path_stays_in_the_data_directory(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (tmp_path / "secret.pdf").write_bytes(b"x")
    (data / "link.pdf").symlink_to(tmp_path / "secret.pdf")
    (data / "a.pdf").write_bytes(b"x")
    assert stored_path(data, "a.pdf") == (data / "a.pdf").resolve()
    for path in ("../secret.pdf", "link.pdf", "missing.pdf", str(tmp_path / "secret.pdf")):
        assert stored_path(data, path) is None, path


async def test_view_page_tool(sessions, tmp_path, pdf, add_modules):
    folder = tmp_path / "os"
    folder.mkdir()
    (folder / "VL.pdf").write_bytes(pdf(["Automat", ""]))
    (folder / "notes.txt").write_text("plain")
    (folder / "weg.pdf").write_bytes(pdf(["x"]))
    async with sessions() as session:
        await add_modules(session, {"os": "Betriebssysteme"})
        await index_files(session, tmp_path)
        await extract_pending(session, tmp_path)
        ids = {f.path: f.id for f in (await session.scalars(select(File))).all()}
    (folder / "weg.pdf").unlink()

    async with Client(build_server(sessions, data_dir=tmp_path)) as client:
        vl = ids["os/VL.pdf"]
        result = await client.call_tool("view_page", {"file_id": vl, "page": 1})
        assert not result.is_error, result.content
        label, image = result.content
        assert label.text == "os/VL.pdf, p. 1 of 2"
        assert image.type == "image"
        assert image.mime_type in ("image/png", "image/jpeg")
        assert max(Image.open(io.BytesIO(base64.b64decode(image.data))).size) == LONG_EDGES[0]

        for args, text in [
            ({"file_id": vl, "page": 3}, "has 2 pages"),
            ({"file_id": 9999, "page": 1}, "No document"),
            ({"file_id": ids["os/notes.txt"], "page": 1}, "Only PDF"),
            ({"file_id": ids["os/weg.pdf"], "page": 1}, "no longer"),
        ]:
            result = await client.call_tool("view_page", args)
            assert result.is_error
            assert text in result.content[0].text

        # an empty page points to view_page
        read = await client.call_tool("read_document", {"file_id": vl})
        assert "No text on page 2" in read.structured_content["note"]
        read = await client.call_tool("read_document", {"file_id": vl, "last_page": 1})
        assert "No text" not in read.structured_content["note"]
