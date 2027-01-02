"""Database models.

Modules are managed with the `athena modules` CLI. Everything else (files, pages,
exercise sheets, deadlines, submitted state) is written by the crawler.
"""

import datetime as dt
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Computed,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

JsonDict = JSON().with_variant(JSONB(), "postgresql")


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def _str_enum(enum: type[StrEnum]) -> Enum:
    """Store enums as plain strings (no native Postgres enum types to migrate)."""
    return Enum(
        enum,
        native_enum=False,
        length=32,
        values_callable=lambda e: [m.value for m in e],
        validate_strings=True,
    )


class ItemKind(StrEnum):
    EXERCISE_SHEET = "exercise_sheet"


class Source(StrEnum):
    SCHEDULE = "schedule"  # not written any more; kept for existing rows
    CRAWLER = "crawler"
    BOT = "bot"  # not written any more; kept for existing rows
    MANUAL = "manual"  # the `athena modules` CLI
    WEB = "web"  # the web app: modules, configuration changes, requested jobs


class TimestampMixin:
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Module(TimestampMixin, Base):
    """A course, managed with `athena modules add/remove` (see docs/reference.md#cli)."""

    __tablename__ = "modules"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(64), unique=True)
    """Short id, e.g. "os"; also the module's folder below the data directory."""
    name: Mapped[str] = mapped_column(String(200))
    ilias_refs: Mapped[list[int]] = mapped_column(ARRAY(BigInteger), server_default="{}")
    """ILIAS course ref_ids; with several, each course gets a subfolder named by its ref."""

    items: Mapped[list["Item"]] = relationship(back_populates="module")


class Item(TimestampMixin, Base):
    """An exercise sheet (detected from file names or an ILIAS assignment)."""

    __tablename__ = "items"
    __table_args__ = (UniqueConstraint("module_id", "kind", "number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), index=True)
    kind: Mapped[ItemKind] = mapped_column(_str_enum(ItemKind))
    number: Mapped[int | None]
    title: Mapped[str | None] = mapped_column(String(300))
    source: Mapped[Source] = mapped_column(_str_enum(Source))

    due_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    """Submission deadline (see athena.deadlines)."""
    due_source: Mapped[str | None] = mapped_column(String(16))
    """Where a sheet's deadline comes from: `ilias` or `sheet` (null without a deadline)."""
    submitted: Mapped[bool | None]
    """Set by the crawler when it finds an own ILIAS submission, never reset (see
    athena.submissions). Rows from earlier versions may have been marked by hand."""

    module: Mapped[Module] = relationship(back_populates="items")
    files: Mapped[list["File"]] = relationship(back_populates="item")


class File(TimestampMixin, Base):
    """A downloaded document (stored on disk, metadata here)."""

    __tablename__ = "files"

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int | None] = mapped_column(
        ForeignKey("modules.id", ondelete="SET NULL"), index=True
    )
    item_id: Mapped[int | None] = mapped_column(
        ForeignKey("items.id", ondelete="SET NULL"), index=True
    )
    path: Mapped[str] = mapped_column(Text, unique=True)
    """Path relative to the data directory."""
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    mime_type: Mapped[str | None] = mapped_column(String(100))
    ilias_id: Mapped[str | None] = mapped_column(String(100), index=True)
    source_url: Mapped[str | None] = mapped_column(Text)
    downloaded_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    # --- text extraction (see athena.extract) ---
    text_sha256: Mapped[str | None] = mapped_column(String(64))
    """Hash of the file version the stored text was extracted from (None = not yet)."""
    page_count: Mapped[int | None]
    extraction_error: Mapped[str | None] = mapped_column(Text)

    item: Mapped[Item | None] = relationship(back_populates="files")
    module: Mapped[Module | None] = relationship()
    pages: Mapped[list["DocumentPage"]] = relationship(
        back_populates="file", cascade="all, delete-orphan", passive_deletes=True
    )


# German + English stemming, since lecture material mixes both.
SEARCH_VECTOR_SQL = (
    "to_tsvector('german'::regconfig, coalesce(text, '')) || "
    "to_tsvector('english'::regconfig, coalesce(text, ''))"
)


class DocumentPage(Base):
    """Extracted text of one page (PDF) or of a whole plain-text file (page 1)."""

    __tablename__ = "document_pages"
    __table_args__ = (
        UniqueConstraint("file_id", "page"),
        Index("ix_document_pages_search", "search", postgresql_using="gin"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("files.id", ondelete="CASCADE"))
    page: Mapped[int]
    """1-based page number."""
    text: Mapped[str] = mapped_column(Text)
    search: Mapped[str] = mapped_column(TSVECTOR, Computed(SEARCH_VECTOR_SQL, persisted=True))

    file: Mapped[File] = relationship(back_populates="pages")


class OutlineEntry(Base):
    """One chapter of a document, from its PDF bookmarks (see athena.outline)."""

    __tablename__ = "outline_entries"
    __table_args__ = (Index("ix_outline_entries_file_page", "file_id", "first_page"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("files.id", ondelete="CASCADE"))
    position: Mapped[int]
    level: Mapped[int]
    title: Mapped[str] = mapped_column(Text)
    first_page: Mapped[int]
    last_page: Mapped[int]


class Event(Base):
    """Append-only log of changes: who changed what, and when."""

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    source: Mapped[Source] = mapped_column(_str_enum(Source))
    action: Mapped[str] = mapped_column(String(64))
    entity: Mapped[str | None] = mapped_column(String(32))
    entity_id: Mapped[str | None] = mapped_column(String(64))
    data: Mapped[dict[str, Any]] = mapped_column(JsonDict, default=dict)


class Heartbeat(Base):
    """Last sign of life of a long-running process (`worker`, `bot`), see athena.health."""

    __tablename__ = "heartbeats"

    component: Mapped[str] = mapped_column(String(32), primary_key=True)
    at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    data: Mapped[dict[str, Any]] = mapped_column(JsonDict, default=dict)
    """E.g. the worker's state (`idle`, `crawling`), start time and next planned crawl."""


class JobKind(StrEnum):
    CRAWL = "crawl"
    """Crawl now (download, index, extract), like a scheduled crawl."""
    INDEX = "index"
    """Index and extract files already on disk (uploads); nothing is downloaded."""
    TEST_LOGIN = "test_login"
    """Log in to ILIAS once with the current credentials; nothing is downloaded."""


class JobState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class Job(Base):
    """Work the web process asks the worker to do (see athena.jobs): Postgres is the queue."""

    __tablename__ = "jobs"
    __table_args__ = (
        Index("ix_jobs_state_id", "state", "id"),
        # at most one queued job per kind: request_job inserts or returns the waiting one
        Index(
            "uq_jobs_queued_kind",
            "kind",
            unique=True,
            postgresql_where=text("state = 'queued'"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[JobKind] = mapped_column(_str_enum(JobKind))
    state: Mapped[JobState] = mapped_column(_str_enum(JobState), default=JobState.QUEUED)
    requested_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    started_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    progress: Mapped[str | None] = mapped_column(String(32))
    """Current step of a running job, e.g. `download` (see athena.jobs.PROGRESS)."""
    result: Mapped[dict[str, Any] | None] = mapped_column(JsonDict)
    """Outcome of a finished job; for `crawl` the same data as its `crawl` event."""
    error: Mapped[str | None] = mapped_column(Text)
    """Why the job failed, in plain words, never with secrets."""
