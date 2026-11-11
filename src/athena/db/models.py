"""Database models.

Static data (semesters, modules, planned sessions) is synced from the
semester YAML files. Dynamic state (attended, submitted, points, ...) is
written by the crawler, the Telegram bot or by hand and is never overwritten
by a re-sync.
"""

import datetime as dt
from decimal import Decimal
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
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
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
    LECTURE = "lecture"
    TUTORIAL = "tutorial"
    EXERCISE_SHEET = "exercise_sheet"
    EXAM = "exam"


class Source(StrEnum):
    SCHEDULE = "schedule"  # generated from the semester YAML
    CRAWLER = "crawler"
    BOT = "bot"
    MANUAL = "manual"


class TimestampMixin:
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Semester(TimestampMixin, Base):
    __tablename__ = "semesters"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    label: Mapped[str] = mapped_column(String(64))
    start_date: Mapped[dt.date]
    end_date: Mapped[dt.date]

    modules: Mapped[list["Module"]] = relationship(back_populates="semester")


class Module(TimestampMixin, Base):
    __tablename__ = "modules"
    __table_args__ = (UniqueConstraint("semester_id", "key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    semester_id: Mapped[str] = mapped_column(ForeignKey("semesters.id", ondelete="CASCADE"))
    key: Mapped[str] = mapped_column(String(64))
    """Short id from the YAML, e.g. "os"."""
    name: Mapped[str] = mapped_column(String(200))
    ects: Mapped[Decimal | None] = mapped_column(Numeric(4, 1))
    ilias_ref: Mapped[int | None] = mapped_column(BigInteger)
    config: Mapped[dict[str, Any]] = mapped_column(JsonDict, default=dict)
    """Full module definition from the YAML (sheet rules, admission, exam)."""

    semester: Mapped[Semester] = relationship(back_populates="modules")
    items: Mapped[list["Item"]] = relationship(back_populates="module")


class Item(TimestampMixin, Base):
    """Anything you attend, hand in or sit: lecture, tutorial, exercise sheet, exam."""

    __tablename__ = "items"
    __table_args__ = (UniqueConstraint("module_id", "kind", "number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), index=True)
    kind: Mapped[ItemKind] = mapped_column(_str_enum(ItemKind))
    number: Mapped[int | None]
    title: Mapped[str | None] = mapped_column(String(300))
    source: Mapped[Source] = mapped_column(_str_enum(Source))

    starts_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    due_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    """Submission deadline (sheets) or registration deadline (exams)."""
    due_source: Mapped[str | None] = mapped_column(String(16))
    """Where a sheet's deadline comes from: `ilias`, `text` (sheet PDF) or `rhythm`."""
    room: Mapped[str | None] = mapped_column(String(100))
    cancelled: Mapped[bool] = mapped_column(default=False)

    # --- personal state (never touched by the YAML sync) ---
    attended: Mapped[bool | None]
    submitted: Mapped[bool | None]
    presented: Mapped[bool | None]
    points: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    max_points: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    grade: Mapped[Decimal | None] = mapped_column(Numeric(3, 1))
    notes: Mapped[str | None] = mapped_column(Text)

    module: Mapped[Module] = relationship(back_populates="items")
    files: Mapped[list["File"]] = relationship(back_populates="item")

    @property
    def has_personal_state(self) -> bool:
        return any(
            v is not None
            for v in (
                self.attended,
                self.submitted,
                self.presented,
                self.points,
                self.grade,
                self.notes,
            )
        )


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


class ExamTask(Base):
    """One task of a past exam (see athena.exams)."""

    __tablename__ = "exam_tasks"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("files.id", ondelete="CASCADE"), index=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), index=True)
    number: Mapped[int]
    title: Mapped[str | None] = mapped_column(Text)
    first_page: Mapped[int]
    last_page: Mapped[int]
    solution_file_id: Mapped[int | None] = mapped_column(
        ForeignKey("files.id", ondelete="SET NULL")
    )
    solution_first_page: Mapped[int | None]
    solution_last_page: Mapped[int | None]

    links: Mapped[list["ExamTaskLink"]] = relationship(
        cascade="all, delete-orphan", passive_deletes=True, order_by="ExamTaskLink.rank"
    )


class ExamTaskLink(Base):
    """A lecture page related to an exam task (full-text match), best first."""

    __tablename__ = "exam_task_links"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    task_id: Mapped[int] = mapped_column(
        ForeignKey("exam_tasks.id", ondelete="CASCADE"), index=True
    )
    file_id: Mapped[int] = mapped_column(ForeignKey("files.id", ondelete="CASCADE"), index=True)
    page: Mapped[int]
    score: Mapped[float]
    rank: Mapped[int]


class OutlineEntry(Base):
    """One chapter / slide title of a document (see athena.outline)."""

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
