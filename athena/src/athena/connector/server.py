"""MCP tools exposed to Claude. All tools are read-only."""

import datetime as dt
from decimal import Decimal

from mcp.server.mcpserver import MCPServer
from mcp_types import ToolAnnotations
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from athena.db.models import File, Item, ItemKind, Module
from athena.search import read_pages, search

INSTRUCTIONS = """\
athena holds the user's university course material (KIT): lecture slides, exercise
sheets and other files downloaded from ILIAS, with their text extracted per page.

How to use it:
- To answer questions about course content, call search_documents first (German and
  English both work; it matches word stems), then read_document on the most relevant
  pages for full context. Prefer reading a few pages around a hit over guessing.
- Use list_modules to see the courses, list_files to browse a course's documents, and
  open_assignments for exercise sheets that are not marked as submitted yet and for
  upcoming exams.
- When you use the material, cite it as <file path>, p. <page>.
- Pages can be empty when a PDF has no extractable text (e.g. scanned slides).
"""

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)


class SearchResult(BaseModel):
    file_id: int
    path: str
    page: int
    page_count: int | None
    module: str | None = Field(description="Module id, e.g. 'os'")
    module_name: str | None
    semester: str | None
    snippet: str = Field(description="Matching text, matches wrapped in **")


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
    semester: str
    ects: float | None
    files: int
    open_sheets: int


class FileInfo(BaseModel):
    file_id: int
    path: str
    page_count: int | None
    exercise_sheet: int | None = Field(None, description="Sheet number if this is a sheet")
    downloaded_at: dt.datetime


class Assignment(BaseModel):
    module: str
    module_name: str
    kind: str = Field(description="exercise_sheet or exam")
    number: int | None
    title: str | None
    starts_at: dt.datetime | None = Field(None, description="Exam date")
    due_at: dt.datetime | None = Field(None, description="Submission / registration deadline")
    file_ids: list[int] = []


def _float(value: Decimal | None) -> float | None:
    return float(value) if value is not None else None


def build_server(sessions: async_sessionmaker[AsyncSession], max_pages: int = 20) -> MCPServer:
    server = MCPServer(
        "athena",
        title="athena: course material",
        instructions=INSTRUCTIONS,
    )

    @server.tool(annotations=READ_ONLY)
    async def search_documents(
        query: str,
        module: str | None = None,
        semester: str | None = None,
        limit: int = 10,
    ) -> list[SearchResult]:
        """Full-text search over all course documents, ranked by relevance, one hit per page.

        Args:
            query: Search terms. Supports "exact phrases", OR, and -excluded words.
            module: Optional module id (e.g. "os") or part of the module name.
            semester: Optional semester id (e.g. "ws25").
            limit: Maximum number of hits (1-50).
        """
        async with sessions() as session:
            hits = await search(
                session, query, module=module, semester=semester, limit=max(1, min(limit, 50))
            )
        return [
            SearchResult(
                file_id=h.file_id,
                path=h.path,
                page=h.page,
                page_count=h.page_count,
                module=h.module_key,
                module_name=h.module_name,
                semester=h.semester_id,
                snippet=" ".join(h.snippet.split()),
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
                raise ValueError(f"No document with file_id {file_id}")
            pages = await read_pages(session, file_id, first_page, last)

        note = None
        if file.text_sha256 is None:
            note = "Text has not been extracted yet."
        elif file.extraction_error:
            note = f"Text extraction failed: {file.extraction_error}"
        elif file.page_count and last < file.page_count:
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
    async def list_modules(semester: str | None = None) -> list[ModuleInfo]:
        """List the courses (modules) with file counts and number of open exercise sheets.

        Args:
            semester: Optional semester id (e.g. "ws25"); default: all semesters.
        """
        files = select(func.count(File.id)).where(File.module_id == Module.id).scalar_subquery()
        open_sheets = (
            select(func.count(Item.id))
            .where(
                Item.module_id == Module.id,
                Item.kind == ItemKind.EXERCISE_SHEET,
                Item.submitted.is_not(True),
                Item.cancelled.is_(False),
            )
            .scalar_subquery()
        )
        stmt = select(Module, files, open_sheets).order_by(Module.semester_id.desc(), Module.key)
        if semester:
            stmt = stmt.where(Module.semester_id == semester)
        async with sessions() as session:
            rows = (await session.execute(stmt)).all()
        return [
            ModuleInfo(
                id=m.key,
                name=m.name,
                semester=m.semester_id,
                ects=_float(m.ects),
                files=n_files,
                open_sheets=n_open,
            )
            for m, n_files, n_open in rows
        ]

    @server.tool(annotations=READ_ONLY)
    async def list_files(
        module: str, semester: str | None = None, path_contains: str | None = None
    ) -> list[FileInfo]:
        """List the documents of one module, newest first.

        Args:
            module: Module id (e.g. "os").
            semester: Optional semester id; default: all semesters.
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
        if semester:
            stmt = stmt.where(Module.semester_id == semester)
        if path_contains:
            stmt = stmt.where(File.path.ilike(f"%{path_contains}%"))
        async with sessions() as session:
            rows = (await session.execute(stmt)).all()
        return [
            FileInfo(
                file_id=f.id,
                path=f.path,
                page_count=f.page_count,
                exercise_sheet=number,
                downloaded_at=f.downloaded_at,
            )
            for f, number in rows
        ]

    @server.tool(annotations=READ_ONLY)
    async def open_assignments() -> list[Assignment]:
        """Exercise sheets not marked as submitted yet, and upcoming exams.

        Sorted by deadline (sheets without a known deadline last).
        """
        now = dt.datetime.now(dt.UTC)
        stmt = (
            select(Item, Module)
            .join(Module, Module.id == Item.module_id)
            .where(Item.cancelled.is_(False))
            .where(
                ((Item.kind == ItemKind.EXERCISE_SHEET) & Item.submitted.is_not(True))
                | (
                    (Item.kind == ItemKind.EXAM)
                    & ((Item.starts_at.is_(None)) | (Item.starts_at >= now))
                )
            )
            .order_by(Item.due_at.asc().nulls_last(), Module.key, Item.number)
        )
        async with sessions() as session:
            rows = (await session.execute(stmt)).all()
            file_ids: dict[int, list[int]] = {}
            item_ids = [item.id for item, _ in rows]
            if item_ids:
                for item_id, fid in (
                    await session.execute(
                        select(File.item_id, File.id).where(File.item_id.in_(item_ids))
                    )
                ).all():
                    file_ids.setdefault(item_id, []).append(fid)
        return [
            Assignment(
                module=m.key,
                module_name=m.name,
                kind=item.kind.value,
                number=item.number,
                title=item.title,
                starts_at=item.starts_at,
                due_at=item.due_at,
                file_ids=sorted(file_ids.get(item.id, [])),
            )
            for item, m in rows
        ]

    return server
