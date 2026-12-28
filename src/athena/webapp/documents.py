"""Documents Claude can't read (`/unreadable`): scans without text and files whose text
could not be extracted. The settings page counts them and links here."""

from sqlalchemy import ColumnElement, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request
from starlette.responses import Response

from athena.db.models import DocumentPage, File
from athena.webapp.site import Site

MAX_LISTED = 100
"""Documents listed per kind (the count is always shown)."""


def without_text() -> ColumnElement[bool]:
    """Extracted, but no page has text (a scan)."""
    has_text = exists().where(DocumentPage.file_id == File.id, func.length(DocumentPage.text) > 0)
    return File.text_sha256.is_not(None) & File.extraction_error.is_(None) & ~has_text


def with_error() -> ColumnElement[bool]:
    return File.extraction_error.is_not(None)


async def count_unreadable(session: AsyncSession) -> int:
    query = select(func.count(File.id)).where(or_(without_text(), with_error()))
    return await session.scalar(query) or 0


async def _listed(session: AsyncSession, cond: ColumnElement[bool]) -> tuple[list[File], int]:
    count = await session.scalar(select(func.count(File.id)).where(cond)) or 0
    files = await session.scalars(select(File).where(cond).order_by(File.path).limit(MAX_LISTED))
    return list(files.all()), count


async def unreadable_page(site: Site, request: Request) -> Response:
    async with site.sessions() as session:
        scans, n_scans = await _listed(session, without_text())
        failed, n_failed = await _listed(session, with_error())
    return await site.render(
        request,
        "unreadable.html",
        {
            "active": "settings",
            "groups": [("No text (scanned)", scans, n_scans), ("Not readable", failed, n_failed)],
        },
    )
