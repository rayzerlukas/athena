"""Extract text from downloaded documents into `document_pages`.

PDFs are split per page; plain-text formats become a single page. A file is
(re-)extracted whenever its hash differs from the hash its text came from, so
changed files are picked up automatically. Failures are stored on the file and
don't stop the run. Pages without text (e.g. scanned slides) are kept empty so
page numbers stay correct; OCR can be added later.
"""

import asyncio
from dataclasses import dataclass, field
from pathlib import Path

from pypdf import PdfReader
from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from athena.db.models import DocumentPage, File

TEXT_SUFFIXES = {".txt", ".md", ".tex", ".csv", ".py", ".java", ".c", ".h", ".hs", ".sql"}
PDF_SUFFIXES = {".pdf"}


def is_extractable(path: str) -> bool:
    suffix = Path(path).suffix.lower()
    return suffix in PDF_SUFFIXES or suffix in TEXT_SUFFIXES


def _clean(text: str) -> str:
    # Postgres text cannot contain NUL; also normalise line endings and trailing spaces.
    text = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in text.split("\n")).strip()


def extract_pages(path: Path) -> list[str]:
    """Text per page (1 entry per PDF page, or 1 entry for text files)."""
    if path.suffix.lower() in PDF_SUFFIXES:
        reader = PdfReader(path)
        if reader.is_encrypted:
            reader.decrypt("")  # many lecture PDFs are "encrypted" with an empty password
        return [_clean(page.extract_text() or "") for page in reader.pages]
    return [_clean(path.read_text(encoding="utf-8", errors="replace"))]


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
            pages = await asyncio.to_thread(extract_pages, path)
        except Exception as e:  # broken PDFs, missing files, ...
            file.extraction_error = f"{type(e).__name__}: {e}"[:2000]
            file.text_sha256 = file.sha256  # don't retry until the file changes
            report.failed[file.path] = file.extraction_error
            await session.commit()
            continue

        await session.execute(delete(DocumentPage).where(DocumentPage.file_id == file.id))
        session.add_all(
            DocumentPage(file_id=file.id, page=i, text=text) for i, text in enumerate(pages, 1)
        )
        file.page_count = len(pages)
        file.text_sha256 = file.sha256
        file.extraction_error = None
        await session.commit()

        report.extracted.append(file.path)
        if not any(pages):
            report.without_text.append(file.path)
    return report
