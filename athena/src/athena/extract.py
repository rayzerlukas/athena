"""Extract text from downloaded documents into `document_pages`.

PDFs are split per page; plain-text formats become a single page. A file is
(re-)extracted whenever its hash differs from the hash its text came from, so
changed files are picked up automatically. Failures are stored on the file and
don't stop the run. Pages without text (e.g. scanned slides) are kept empty so
page numbers stay correct; OCR can be added later.
"""

import asyncio
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pypdf import PdfReader
from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from athena.db.models import DocumentPage, File, OutlineEntry
from athena.outline import build_outline

TEXT_SUFFIXES = {".txt", ".md", ".tex", ".csv", ".py", ".java", ".c", ".h", ".hs", ".sql"}
PDF_SUFFIXES = {".pdf"}


def is_extractable(path: str) -> bool:
    suffix = Path(path).suffix.lower()
    return suffix in PDF_SUFFIXES or suffix in TEXT_SUFFIXES


# Older LaTeX PDFs draw umlauts as a separate accent glyph before the vowel, so the
# extracted text reads `f ¨ur`, `L ¨osung` or `ungl¨ucklich`. Optional letter before
# the accent, the (spurious or real) gap, the accent, the vowel.
_DIAERESIS = "\u00a8"
_DECOMPOSED_UMLAUT = re.compile(
    rf"(?P<pre>[^\W\d_])?(?P<gap>[ \t]*){_DIAERESIS}[ \t]*(?P<vowel>[aeiouyAEIOUY\u0131])"
)


def _recombine_umlauts(text: str) -> str:
    """Turn `¨` + vowel back into the umlaut.

    A gap between the previous letter and the accent is ambiguous: `f ¨ur` (one word,
    the PDF just has a gap there) vs. `ist ¨uber` (two words). PDFs are consistent, so
    look at the whole page: if most accents after a letter come with a gap, gaps are
    spurious and are dropped before lowercase umlauts (and in all-caps words); an
    uppercase umlaut after a lowercase letter starts a new word (`die ¨Ubung`).
    Otherwise every gap is a real word boundary and kept.
    """
    if _DIAERESIS not in text:
        return text
    after_letter = [m for m in _DECOMPOSED_UMLAUT.finditer(text) if m["pre"]]
    with_gap = sum(1 for m in after_letter if m["gap"])
    gaps_are_spurious = with_gap > len(after_letter) - with_gap

    def combine(m: re.Match[str]) -> str:
        vowel = "i" if m["vowel"] == "\u0131" else m["vowel"]  # LaTeX \"\i: dotless i
        umlaut = unicodedata.normalize("NFC", vowel + "\u0308")
        pre, gap = m["pre"] or "", m["gap"]
        if pre and gap and gaps_are_spurious and (vowel.islower() or pre.isupper()):
            gap = ""
        return pre + gap + umlaut

    return _DECOMPOSED_UMLAUT.sub(combine, text)


def _normalize(text: str) -> str:
    """Recombine umlauts, then NFKC (ligatures like `ﬁ` → `fi`, non-breaking spaces, …).

    NFKC would turn a remaining stray `¨` into a space plus combining diaeresis, so it
    is applied around those.
    """
    text = _recombine_umlauts(text)
    return _DIAERESIS.join(unicodedata.normalize("NFKC", part) for part in text.split(_DIAERESIS))


def _clean(text: str) -> str:
    # Postgres text cannot contain NUL; also normalise line endings and trailing spaces.
    text = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    text = _normalize(text)
    return "\n".join(line.rstrip() for line in text.split("\n")).strip()


def _bookmarks(reader: PdfReader) -> list[tuple[str, int, int]]:
    """(title, level, 1-based page) of the PDF's bookmarks; empty if unreadable."""
    found: list[tuple[str, int, int]] = []

    def walk(items: list[Any], level: int) -> None:
        for item in items:
            if isinstance(item, list):
                walk(item, level + 1)
                continue
            try:
                page = reader.get_destination_page_number(item)
            except Exception:  # broken destinations are common
                continue
            if page is not None and page >= 0:
                found.append((_clean(str(item.title or "")), level, page + 1))

    try:
        walk(reader.outline, 1)
    except Exception:
        return []
    return found


def extract_document(path: Path) -> tuple[list[str], list[tuple[str, int, int]]]:
    """Text per page (1 entry per PDF page, or 1 entry for text files) and PDF bookmarks."""
    if path.suffix.lower() in PDF_SUFFIXES:
        reader = PdfReader(path)
        if reader.is_encrypted:
            reader.decrypt("")  # many lecture PDFs are "encrypted" with an empty password
        pages = [_clean(page.extract_text() or "") for page in reader.pages]
        return pages, _bookmarks(reader)
    return [_clean(path.read_text(encoding="utf-8", errors="replace"))], []


def extract_pages(path: Path) -> list[str]:
    """Text per page (1 entry per PDF page, or 1 entry for text files)."""
    return extract_document(path)[0]


@dataclass
class ExtractReport:
    extracted: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    without_text: list[str] = field(default_factory=list)
    """Files where no page had any text (likely scans)."""


async def extract_pending(
    session: AsyncSession, data_dir: Path, force: bool = False
) -> ExtractReport:
    """Extract text for new or changed files and commit after each file."""
    report = ExtractReport()
    query = select(File).order_by(File.id)
    if not force:
        query = query.where(or_(File.text_sha256.is_(None), File.text_sha256 != File.sha256))
    files = [f for f in (await session.scalars(query)).all() if is_extractable(f.path)]

    for file in files:
        path = data_dir / file.path
        try:
            pages, bookmarks = await asyncio.to_thread(extract_document, path)
        except Exception as e:  # broken PDFs, missing files, ...
            error = f"{type(e).__name__}: {e}"[:2000]
            file.extraction_error = error
            file.text_sha256 = file.sha256  # don't retry until the file changes
            report.failed[file.path] = error
            await session.commit()
            continue

        await session.execute(delete(DocumentPage).where(DocumentPage.file_id == file.id))
        await session.execute(delete(OutlineEntry).where(OutlineEntry.file_id == file.id))
        session.add_all(
            DocumentPage(file_id=file.id, page=i, text=text) for i, text in enumerate(pages, 1)
        )
        outline = build_outline(pages, bookmarks, Path(file.path).suffix.lower())
        session.add_all(
            OutlineEntry(
                file_id=file.id,
                position=i,
                level=entry.level,
                title=entry.title,
                first_page=entry.first_page,
                last_page=entry.last_page,
            )
            for i, entry in enumerate(outline)
        )
        file.page_count = len(pages)
        file.text_sha256 = file.sha256
        file.extraction_error = None
        await session.commit()

        report.extracted.append(file.path)
        if not any(pages):
            report.without_text.append(file.path)
    return report
