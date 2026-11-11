"""Full-text search over extracted document pages (Postgres FTS, German + English).

Queries use web-search syntax: `paging tlb`, `"page table"`, `scheduling -linux`.
Results are pages with a short highlighted snippet.

Ranking happens in two steps: Postgres ranks matching pages (`ts_rank_cd`) and returns
the best candidates; then they are re-scored and folded here:

- the rank saturates (`rank / (rank + 0.5)`, as in BM25): a page that repeats a word
  twenty times is not ten times as relevant as one that explains it once,
- very long documents (manuals, whole books) and background folders (`Related Work`,
  `Literatur`, …) are ranked down, so lecture material comes first,
- identical files (same hash, e.g. one PDF in two folders) and identical page texts
  (the same slide in two decks) appear once,
- a file shows up with at most `per_file` hits; further matching pages, including
  neighbouring pages (animation steps of one slide), are folded into its best hit as
  `other_pages`.

A query naming an exercise sheet (`Übungsblatt 2`, `Blatt 3 Deadlock`, `assignment 2`)
searches the files attached to that sheet, whatever the sheet is called in its file name.
"""

import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import ColumnElement, Select, func, literal_column, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from athena.db.models import DocumentPage, File, Item, ItemKind, Module, OutlineEntry
from athena.submissions import SUBMISSION_PATH_SQL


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
    other_pages: tuple[int, ...] = ()
    """Further matching pages of the same file that were folded into this hit."""
    chapter: str | None = None
    """Title of the deepest outline entry containing the page (see athena.outline)."""


AnySelect = Select[*tuple[Any, ...]]
"""A SELECT with any columns (SQLAlchemy 2.1 types `Select` by its column types)."""

GERMAN = literal_column("'german'::regconfig")
ENGLISH = literal_column("'english'::regconfig")

CANDIDATES = 200
"""Pages fetched from Postgres before re-scoring and folding."""
SATURATION = 0.5
"""Postgres rank at which the score reaches half its maximum."""
LONG_DOCUMENT_PAGES = 100
"""Documents longer than this are ranked down (factor (pages / 100) ** -0.75)."""
BACKGROUND_FACTOR = 0.3
_BACKGROUND_FOLDER = re.compile(
    r"related[\s_-]*work|further[\s_-]*reading|literatur|papers?$|zusatzmaterial"
    r"|weiterführend|background|archiv",
    re.IGNORECASE,
)
_SHEET_REFERENCE = re.compile(
    r"(?<!\w)(?:übungsblatt|uebungsblatt|aufgabenblatt|blatt|übung|uebung|sheet"
    r"|assignment|exercise|asst)[\s_-]*(?:nr\.?\s*|no\.?\s*)?0*(\d{1,2})(?!\w)",
    re.IGNORECASE,
)


def tsquery(query: str) -> ColumnElement[Any]:
    return func.websearch_to_tsquery(GERMAN, query).op("||")(
        func.websearch_to_tsquery(ENGLISH, query)
    )


def _snippet(tsq: ColumnElement[Any]) -> ColumnElement[Any]:
    return func.ts_headline(
        GERMAN,
        DocumentPage.text,
        tsq,
        "MaxFragments=2, MinWords=5, MaxWords=25, StartSel=**, StopSel=**",
    )


def score(rank: float, path: str, page_count: int | None) -> float:
    """Postgres rank saturated and adjusted for document length and folder (0..1)."""
    rank = rank / (rank + SATURATION)
    if page_count and page_count > LONG_DOCUMENT_PAGES:
        rank *= (page_count / LONG_DOCUMENT_PAGES) ** -0.75
    folders = path.split("/")[:-1]
    if any(_BACKGROUND_FOLDER.search(folder) for folder in folders):
        rank *= BACKGROUND_FACTOR
    return rank


def sheet_reference(query: str) -> tuple[int, str] | None:
    """`Übungsblatt 2 deadlock` -> (2, "deadlock"); None if the query names no sheet."""
    match = _SHEET_REFERENCE.search(query)
    if match is None:
        return None
    rest = (query[: match.start()] + " " + query[match.end() :]).strip()
    return int(match.group(1)), " ".join(rest.split())


@dataclass
class _Candidate:
    file_id: int
    path: str
    page: int
    page_count: int | None
    semester_id: str | None
    module_key: str | None
    module_name: str | None
    sha256: str
    text_hash: str
    score: float
    other_pages: list[int] = field(default_factory=list)


def _filtered(
    stmt: AnySelect,
    module: str | None,
    semester: str | None,
    include_submissions: bool = False,
) -> AnySelect:
    if not include_submissions:  # own uploads are not course material
        stmt = stmt.where(File.path.op("!~*")(SUBMISSION_PATH_SQL))
    if module:
        stmt = stmt.where(or_(Module.key == module, Module.name.ilike(f"%{module}%")))
    if semester:
        stmt = stmt.where(Module.semester_id == semester)
    return stmt


def _pages_select(*columns: ColumnElement[Any]) -> AnySelect:
    normalized = func.regexp_replace(DocumentPage.text, r"\s+", " ", "g")
    return (
        select(
            DocumentPage.file_id,
            File.path,
            DocumentPage.page,
            File.page_count,
            Module.semester_id,
            Module.key,
            Module.name,
            File.sha256,
            func.md5(func.lower(normalized)),
            *columns,
        )
        .join(File, File.id == DocumentPage.file_id)
        .outerjoin(Module, Module.id == File.module_id)
    )


async def _candidates(
    session: AsyncSession,
    tsq: ColumnElement[Any],
    module: str | None,
    semester: str | None,
    file_ids: list[int] | None = None,
    include_submissions: bool = False,
) -> list[_Candidate]:
    rank = func.ts_rank_cd(DocumentPage.search, tsq)
    stmt = (
        _pages_select(rank)
        .where(DocumentPage.search.op("@@")(tsq))
        .order_by(rank.desc(), File.path, DocumentPage.page)
        .limit(CANDIDATES)
    )
    if file_ids is not None:
        stmt = stmt.where(DocumentPage.file_id.in_(file_ids))
    rows = (await session.execute(_filtered(stmt, module, semester, include_submissions))).all()
    return [_Candidate(*row[:9], score=score(row[9], row[1], row[3])) for row in rows]


def fold(candidates: list[_Candidate], limit: int, per_file: int) -> list[_Candidate]:
    """Best `limit` candidates after removing duplicates and folding pages per file."""
    ordered = sorted(candidates, key=lambda c: (-c.score, c.path, c.page))
    chosen: list[_Candidate] = []
    hits_of_file: dict[int, list[_Candidate]] = {}
    covered: dict[int, dict[int, _Candidate]] = {}
    """file -> page -> the hit that page belongs to (shown or folded)."""
    file_of_hash: dict[str, int] = {}
    texts: set[str] = set()
    for c in ordered:
        if file_of_hash.setdefault(c.sha256, c.file_id) != c.file_id:
            continue  # identical file in another folder
        pages = covered.setdefault(c.file_id, {})
        same_file = hits_of_file.setdefault(c.file_id, [])
        # Neighbours of a shown or folded page (animation steps) join that hit.
        owner = pages.get(c.page - 1) or pages.get(c.page + 1)
        if owner is None and len(same_file) >= per_file:
            owner = same_file[0]
        if owner is not None:
            owner.other_pages.append(c.page)
            pages[c.page] = owner
            continue
        if c.text_hash in texts:
            continue  # identical page in another document
        texts.add(c.text_hash)
        pages[c.page] = c
        same_file.append(c)
        chosen.append(c)
    return chosen[:limit]


async def _hits(
    session: AsyncSession, chosen: list[_Candidate], tsq: ColumnElement[Any] | None
) -> list[SearchHit]:
    """Turn candidates into hits, with snippets computed only for these pages."""
    if not chosen:
        return []
    keys = [(c.file_id, c.page) for c in chosen]
    if tsq is None:  # whole-sheet hits: the start of the page
        text = func.regexp_replace(DocumentPage.text, r"\s+", " ", "g")
        snippet = func.left(text, 200)
    else:
        snippet = _snippet(tsq)
    rows = await session.execute(
        select(DocumentPage.file_id, DocumentPage.page, snippet).where(
            tuple_(DocumentPage.file_id, DocumentPage.page).in_(keys)
        )
    )
    snippets = {(f, p): s for f, p, s in rows.all()}
    chapters = await chapters_of(session, keys)
    return [
        SearchHit(
            file_id=c.file_id,
            path=c.path,
            page=c.page,
            page_count=c.page_count,
            semester_id=c.semester_id,
            module_key=c.module_key,
            module_name=c.module_name,
            rank=round(c.score, 6),
            snippet=snippets.get((c.file_id, c.page), ""),
            other_pages=tuple(sorted(c.other_pages)),
            chapter=chapters.get((c.file_id, c.page)),
        )
        for c in chosen
    ]


async def chapters_of(
    session: AsyncSession, keys: list[tuple[int, int]]
) -> dict[tuple[int, int], str]:
    """(file, page) -> title of the deepest outline entry containing that page."""
    if not keys:
        return {}
    entries = (
        await session.execute(
            select(
                OutlineEntry.file_id,
                OutlineEntry.level,
                OutlineEntry.title,
                OutlineEntry.first_page,
                OutlineEntry.last_page,
            ).where(OutlineEntry.file_id.in_({f for f, _ in keys}))
        )
    ).all()
    chapters: dict[tuple[int, int], str] = {}
    for file_id, page in keys:
        containing = [
            (level, first, title)
            for f, level, title, first, last in entries
            if f == file_id and first <= page <= last
        ]
        if containing:
            chapters[(file_id, page)] = max(containing)[2]  # deepest, then latest start
    return chapters


async def _sheet_search(
    session: AsyncSession,
    number: int,
    rest: str,
    module: str | None,
    semester: str | None,
    limit: int,
    per_file: int,
    include_submissions: bool = False,
) -> list[SearchHit]:
    """Search within the files of exercise sheet `number`; without terms: their first pages."""
    stmt = (
        select(File.id)
        .join(Item, Item.id == File.item_id)
        .join(Module, Module.id == Item.module_id)
        .where(Item.kind == ItemKind.EXERCISE_SHEET, Item.number == number)
    )
    file_ids = list(
        (await session.scalars(_filtered(stmt, module, semester, include_submissions))).all()
    )
    if not file_ids:
        return []
    if rest:
        tsq = tsquery(rest)
        found = await _candidates(session, tsq, module, semester, file_ids, include_submissions)
        if found:
            return await _hits(session, fold(found, limit, per_file), tsq)

    first_pages = _filtered(
        _pages_select().where(DocumentPage.file_id.in_(file_ids), DocumentPage.page == 1),
        module,
        semester,
        include_submissions,
    ).order_by(Module.semester_id.desc(), File.path)
    rows = (await session.execute(first_pages)).all()
    candidates = [_Candidate(*row, score=1.0) for row in rows]
    return await _hits(session, fold(candidates, limit, per_file), None)


async def search(
    session: AsyncSession,
    query: str,
    module: str | None = None,
    semester: str | None = None,
    limit: int = 10,
    per_file: int = 2,
    include_submissions: bool = False,
) -> list[SearchHit]:
    """Ranked page hits for `query`; see the module docstring for the ranking rules.

    Own submissions (files in ILIAS submission folders) are left out unless
    `include_submissions`.
    """
    query = query.strip()
    if not query:
        return []
    if (ref := sheet_reference(query)) is not None:
        number, rest = ref
        hits = await _sheet_search(
            session, number, rest, module, semester, limit, per_file, include_submissions
        )
        if hits:
            return hits
    tsq = tsquery(query)
    candidates = await _candidates(
        session, tsq, module, semester, include_submissions=include_submissions
    )
    return await _hits(session, fold(candidates, limit, max(per_file, 1)), tsq)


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
