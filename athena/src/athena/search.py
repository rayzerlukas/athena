"""Full-text search over extracted document pages (Postgres FTS, German + English).

Queries use web-search syntax: `paging tlb`, `"page table"`, `scheduling -linux`.
Results are ranked per page and carry a short highlighted snippet.
"""

from dataclasses import dataclass

from sqlalchemy import Select, func, literal_column, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from athena.db.models import DocumentPage, File, Module


@dataclass(frozen=True)
class SearchHit:
    file_id: int
    path: str
    page: int
    page_count: int | None
    semester_id: str | None
    module_key: str | None
    module_name: str | None
    rank: float
    snippet: str


GERMAN = literal_column("'german'::regconfig")
ENGLISH = literal_column("'english'::regconfig")


def _tsquery(query: str):
    return func.websearch_to_tsquery(GERMAN, query).op("||")(
        func.websearch_to_tsquery(ENGLISH, query)
    )


async def search(
    session: AsyncSession,
    query: str,
    module: str | None = None,
    semester: str | None = None,
    limit: int = 10,
) -> list[SearchHit]:
    query = query.strip()
    if not query:
        return []
    tsq = _tsquery(query)
    rank = func.ts_rank_cd(DocumentPage.search, tsq).label("rank")
    snippet = func.ts_headline(
        GERMAN,
        DocumentPage.text,
        tsq,
        "MaxFragments=2, MinWords=5, MaxWords=25, StartSel=**, StopSel=**",
    ).label("snippet")

    stmt: Select = (
        select(DocumentPage.file_id, File.path, DocumentPage.page, File.page_count)
        .add_columns(Module.semester_id, Module.key, Module.name, rank, snippet)
        .join(File, File.id == DocumentPage.file_id)
        .outerjoin(Module, Module.id == File.module_id)
        .where(DocumentPage.search.op("@@")(tsq))
        .order_by(rank.desc(), File.path, DocumentPage.page)
        .limit(limit)
    )
    if module:
        stmt = stmt.where(or_(Module.key == module, Module.name.ilike(f"%{module}%")))
    if semester:
        stmt = stmt.where(Module.semester_id == semester)

    rows = (await session.execute(stmt)).all()
    return [SearchHit(*row) for row in rows]


async def read_pages(
    session: AsyncSession, file_id: int, first: int = 1, last: int | None = None
) -> list[tuple[int, str]]:
    """Text of pages `first..last` (inclusive, 1-based) of one file."""
    stmt = (
        select(DocumentPage.page, DocumentPage.text)
        .where(DocumentPage.file_id == file_id, DocumentPage.page >= first)
        .order_by(DocumentPage.page)
    )
    if last is not None:
        stmt = stmt.where(DocumentPage.page <= last)
    return [(p, t) for p, t in (await session.execute(stmt)).all()]
