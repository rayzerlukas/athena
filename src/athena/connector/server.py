"""MCP tools exposed to Claude. All tools are read-only."""

import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from athena.assignments import open_sheets
from athena.db.models import (
    File,
    Item,
    ItemKind,
    Module,
    OutlineEntry,
)
from athena.extract import PDF_SUFFIXES, is_extractable
from athena.health import load_crawl_health
from athena.search import read_pages, search
from athena.timefmt import local

INSTRUCTIONS = """\
athena holds the user's university course material (KIT): lecture slides, exercise
sheets and other files downloaded from ILIAS, with their text extracted per page.

How to use it:
- To answer questions about course content, call search_documents first (German and
  English both work; it matches word stems), then read_document on the most relevant
  pages for full context. Prefer reading a few pages around a hit over guessing.
  Each file appears at most twice; other_pages lists its further matching pages.
  To find an exercise sheet, search for it by number ("Blatt 2", "Übungsblatt 2 Aufgabe 3"),
  whatever it is called in the file name.
- Search hits name their chapter if the PDF has bookmarks. For a whole lecture or a topic
  within it, call outline on the file first to see its chapters and page ranges, then read
  the relevant pages. Documents without bookmarks have no outline; search and read them.
- Use list_modules to see the courses, list_files to browse a course's documents, and
  open_assignments for exercise sheets that are not marked as submitted yet. athena
  knows no semesters, exam dates or lecture schedules; the modules are the current ones.
- For exam preparation, find past exams of the module with list_files (folders and file
  names like "Klausur", "Altklausur", "Exam") or search_documents, read them with
  read_document, and relate them to the lecture via outline and search.
- Times are local (the user's timezone) with their UTC offset; state them as they are.
- open_assignments and list_modules include crawl: how fresh athena's data is. When
  crawl.stale is true, tell the user, since new sheets, deadlines and files may be
  missing: "athena's data is from <last_success_at>" (or, if it is null, "no crawl has
  succeeded yet"), followed by the reason in last_error if it is set.
- When you use the material, cite it as <file path>, p. <page> (and the chapter if known).
- Pages can be empty when a PDF has no extractable text (e.g. scanned slides).
"""


def _extraction_note(file: File) -> str | None:
    """Why a file has no text (yet), or None if it has been extracted."""
    if not is_extractable(file.path):
        suffix = Path(file.path).suffix.lower() or "without extension"
        return f"athena does not extract text from this file type ({suffix})."
    if file.text_sha256 is None:
        return "Text has not been extracted yet."
    if file.extraction_error:
        return f"Text extraction failed: {file.extraction_error}"
    return None


DEFAULT_TZ = ZoneInfo("Europe/Berlin")

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)


class SearchResult(BaseModel):
    file_id: int
    path: str
    page: int
    page_count: int | None
    module: str | None = Field(description="Module id, e.g. 'os'")
    module_name: str | None
    snippet: str = Field(description="Matching text, matches wrapped in **")
    other_pages: list[int] = Field(
        [], description="Further matching pages of the same file, folded into this hit"
    )
    chapter: str | None = Field(
        None,
        description="Chapter the page belongs to, from the PDF's bookmarks (see outline); "
        "null if the document has none",
    )


class OutlineItemResult(BaseModel):
    title: str
    level: int = Field(description="1 = top level")
    first_page: int
    last_page: int


class Outline(BaseModel):
    file_id: int
    path: str
    page_count: int | None
    entries: list[OutlineItemResult] = Field(
        description="From the PDF's bookmarks; empty if the document has none"
    )
    note: str | None = Field(None, description="Why the outline is empty, if it is")


class Page(BaseModel):
    page: int
    text: str


class Document(BaseModel):
    file_id: int
    path: str
    page_count: int | None
    pages: list[Page]
    note: str | None = Field(None, description="Hints, e.g. that more pages exist")


class ModuleInfo(BaseModel):
    id: str
    name: str
    ilias_refs: list[int] = Field(description="ILIAS course ref ids")
    files: int
    open_sheets: int


class FileInfo(BaseModel):
    file_id: int
    path: str
    page_count: int | None
    exercise_sheet: int | None = Field(None, description="Sheet number if this is a sheet")
    downloaded_at: dt.datetime = Field(description="Local time with UTC offset")


class Assignment(BaseModel):
    module: str
    module_name: str
    kind: str = Field(description="Always exercise_sheet")
    number: int | None
    title: str | None
    due_at: dt.datetime | None = Field(
        default=None,
        description="Submission deadline from ILIAS, local time with UTC offset. "
        "Null: deadline unknown, ILIAS gives none",
    )
    overdue: bool = Field(
        default=False, description="Deadline has passed (only with include_overdue)"
    )
    file_ids: list[int] = []


class CrawlStatus(BaseModel):
    last_success_at: dt.datetime | None = Field(
        description="End of the last successful ILIAS crawl, local time with UTC offset. "
        "Null: no crawl has succeeded yet"
    )
    last_error: str | None = Field(
        description="Why athena's data is not being refreshed (last crawl failed, worker "
        "not running); null if nothing is wrong"
    )
    stale: bool = Field(
        description="True: athena's data may be outdated (last success older than two "
        "crawl intervals, the last crawl failed, or the worker is not running). Tell the user"
    )
    enabled: bool = Field(
        description="False: automatic crawling is switched off, data is never refreshed"
    )


class ModuleList(BaseModel):
    modules: list[ModuleInfo]
    crawl: CrawlStatus


class OpenAssignments(BaseModel):
    assignments: list[Assignment]
    crawl: CrawlStatus


async def _check_module(session: AsyncSession, module: str, by_name: bool = False) -> None:
    """Raise a ToolError naming the valid ids if a module filter matches nothing.

    Without this, a typo in a filter silently returns an empty result, which reads as
    "no material" rather than "wrong id".
    """
    match = Module.key == module
    if by_name:
        match = or_(match, Module.name.ilike(f"%{module}%"))
    if await session.scalar(select(Module.id).where(match).limit(1)) is not None:
        return
    keys = (await session.scalars(select(Module.key).order_by(Module.key))).all()
    hint = " or part of a module name" if by_name else ""
    raise ToolError(
        f"Unknown module {module!r}. Use a module id{hint}; "
        f"valid module ids: {', '.join(keys) or 'none'}."
    )


def build_server(
    sessions: async_sessionmaker[AsyncSession],
    max_pages: int = 20,
    open_sheet_max_age_days: int = 14,
    tz: ZoneInfo = DEFAULT_TZ,
    crawl_interval_minutes: int = 180,
) -> MCPServer:
    """The MCP server; times in results are converted to `tz`.

    `crawl_interval_minutes` is the worker's interval, to judge whether data is stale.
    """
    server = MCPServer(
        "athena",
        title="athena: course material",
        instructions=INSTRUCTIONS,
    )

    async def crawl_status(session: AsyncSession, now: dt.datetime) -> CrawlStatus:
        found = await load_crawl_health(session, now, crawl_interval_minutes)
        return CrawlStatus(
            last_success_at=local(found.last_success_at, tz),
            last_error=found.last_error,
            stale=found.stale,
            enabled=found.enabled,
        )

    @server.tool(annotations=READ_ONLY)
    async def search_documents(
        query: str,
        module: str | None = None,
        limit: int = 10,
        include_submissions: bool = False,
    ) -> list[SearchResult]:
        """Full-text search over all course documents, ranked by relevance.

        One hit per page; a file appears at most twice, its further matching pages are
        listed in other_pages. Lecture material ranks above very long documents and
        background folders (related work, literature). A query like "Blatt 2" or
        "Übungsblatt 2 Aufgabe 3" searches the files of that exercise sheet.

        Args:
            query: Search terms. Supports "exact phrases", OR, and -excluded words.
            module: Optional module id (e.g. "os") or part of the module name.
            limit: Maximum number of hits (1-50).
            include_submissions: Also search the user's own uploaded submissions
                (left out by default, they are not course material).
        """
        async with sessions() as session:
            if module:
                await _check_module(session, module, by_name=True)
            hits = await search(
                session,
                query,
                module=module,
                limit=max(1, min(limit, 50)),
                include_submissions=include_submissions,
            )
        return [
            SearchResult(
                file_id=h.file_id,
                path=h.path,
                page=h.page,
                page_count=h.page_count,
                module=h.module_key,
                module_name=h.module_name,
                snippet=" ".join(h.snippet.split()),
                other_pages=list(h.other_pages),
                chapter=h.chapter,
            )
            for h in hits
        ]

    @server.tool(annotations=READ_ONLY)
    async def read_document(
        file_id: int, first_page: int = 1, last_page: int | None = None
    ) -> Document:
        """Read the extracted text of a document, page by page.

        Args:
            file_id: From search_documents or list_files.
            first_page: First page to return (1-based).
            last_page: Last page (inclusive). At most a limited number of pages per call.
        """
        first_page = max(first_page, 1)
        limit_last = first_page + max_pages - 1
        last = min(last_page, limit_last) if last_page is not None else limit_last
        async with sessions() as session:
            file = await session.get(File, file_id)
            if file is None:
                raise ToolError(
                    f"No document with file_id {file_id}. "
                    "Get file ids from search_documents or list_files."
                )
            pages = await read_pages(session, file_id, first_page, last)

        note = _extraction_note(file)
        if note is None and file.page_count and last < file.page_count:
            note = (
                f"Pages {last + 1}-{file.page_count} not included; "
                f"call again with first_page={last + 1}."
            )
        return Document(
            file_id=file.id,
            path=file.path,
            page_count=file.page_count,
            pages=[Page(page=p, text=t) for p, t in pages],
            note=note,
        )

    @server.tool(annotations=READ_ONLY)
    async def outline(file_id: int) -> Outline:
        """Chapters of a document with their page ranges, from the PDF's bookmarks.

        Use it to find the right section of a lecture before reading pages, and to cite
        chapters. Documents without bookmarks have no outline (see note); use
        search_documents and read_document for them.

        Args:
            file_id: From search_documents or list_files.
        """
        async with sessions() as session:
            file = await session.get(File, file_id)
            if file is None:
                raise ToolError(
                    f"No document with file_id {file_id}. "
                    "Get file ids from search_documents or list_files."
                )
            entries = (
                await session.scalars(
                    select(OutlineEntry)
                    .where(OutlineEntry.file_id == file_id)
                    .order_by(OutlineEntry.position)
                )
            ).all()
        note = None
        if not entries:
            note = _extraction_note(file)
            if note is None and Path(file.path).suffix.lower() not in PDF_SUFFIXES:
                note = (
                    "No outline: outlines exist only for PDFs with bookmarks. "
                    "Use search_documents and read_document instead."
                )
            elif note is None:
                note = (
                    "No outline: this document has no PDF bookmarks. "
                    "Use search_documents and read_document instead."
                )
        return Outline(
            file_id=file.id,
            path=file.path,
            page_count=file.page_count,
            note=note,
            entries=[
                OutlineItemResult(
                    title=e.title, level=e.level, first_page=e.first_page, last_page=e.last_page
                )
                for e in entries
            ],
        )

    @server.tool(annotations=READ_ONLY)
    async def list_modules() -> ModuleList:
        """List the courses (modules) with file counts and number of open exercise sheets.

        crawl says how fresh athena's data is; mention it to the user if crawl.stale.
        """
        files = select(func.count(File.id)).where(File.module_id == Module.id).scalar_subquery()
        open_sheets = (
            select(func.count(Item.id))
            .where(
                Item.module_id == Module.id,
                Item.kind == ItemKind.EXERCISE_SHEET,
                Item.submitted.is_not(True),
            )
            .scalar_subquery()
        )
        stmt = select(Module, files, open_sheets).order_by(Module.key)
        async with sessions() as session:
            rows = (await session.execute(stmt)).all()
            crawl = await crawl_status(session, dt.datetime.now(dt.UTC))
        modules = [
            ModuleInfo(
                id=m.key,
                name=m.name,
                ilias_refs=list(m.ilias_refs),
                files=n_files,
                open_sheets=n_open,
            )
            for m, n_files, n_open in rows
        ]
        return ModuleList(modules=modules, crawl=crawl)

    @server.tool(annotations=READ_ONLY)
    async def list_files(module: str, path_contains: str | None = None) -> list[FileInfo]:
        """List the documents of one module, newest first.

        Args:
            module: Module id (e.g. "os").
            path_contains: Optional case-insensitive filter on the file path.
        """
        stmt = (
            select(File, Item.number)
            .join(Module, Module.id == File.module_id)
            .outerjoin(Item, Item.id == File.item_id)
            .where(Module.key == module)
            .order_by(File.downloaded_at.desc(), File.path)
            .limit(200)
        )
        if path_contains:
            stmt = stmt.where(File.path.ilike(f"%{path_contains}%"))
        async with sessions() as session:
            await _check_module(session, module)
            rows = (await session.execute(stmt)).all()
        return [
            FileInfo(
                file_id=f.id,
                path=f.path,
                page_count=f.page_count,
                exercise_sheet=number,
                downloaded_at=local(f.downloaded_at, tz),
            )
            for f, number in rows
        ]

    @server.tool(annotations=READ_ONLY)
    async def open_assignments(include_overdue: bool = False) -> OpenAssignments:
        """Exercise sheets that still need work.

        A sheet is open if it is not marked as submitted and its ILIAS deadline is not over;
        sheets without a deadline in ILIAS (due_at null: deadline unknown) count as open for
        a limited time after they appeared. Times are local with their UTC offset.
        crawl says how fresh athena's data is; mention it to the user if crawl.stale.

        Args:
            include_overdue: Also list sheets whose deadline has passed (marked overdue).
        """
        now = dt.datetime.now(dt.UTC)
        async with sessions() as session:
            sheets = await open_sheets(
                session,
                now,
                max_age_days=open_sheet_max_age_days,
                include_overdue=include_overdue,
            )
            items = {
                i.id: i
                for i in (
                    await session.scalars(
                        select(Item).where(Item.id.in_([s.item_id for s in sheets]))
                    )
                ).all()
            }
            file_ids: dict[int, list[int]] = {}
            for item_id, fid in (
                await session.execute(
                    select(File.item_id, File.id).where(File.item_id.in_(list(items)))
                )
            ).all():
                if item_id is not None:  # filtered by the query; narrows the type
                    file_ids.setdefault(item_id, []).append(fid)
            crawl = await crawl_status(session, now)

        assignments = [
            Assignment(
                module=s.module,
                module_name=s.module_name,
                kind=ItemKind.EXERCISE_SHEET.value,
                number=s.number,
                title=items[s.item_id].title,
                due_at=local(s.due_at, tz),
                overdue=s.overdue,
                file_ids=sorted(file_ids.get(s.item_id, [])),
            )
            for s in sheets
        ]
        return OpenAssignments(assignments=assignments, crawl=crawl)

    return server
