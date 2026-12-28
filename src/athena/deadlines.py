"""Exercise-sheet deadlines, from ILIAS or else from the sheet itself.

`items.due_source` says where a sheet's deadline comes from:

- `ilias`: its ILIAS exercise assignment (`ilias.exercises.read_exercise_deadlines`).
  Always wins, also when it appears later.
- `sheet`: the due date printed on the sheet (`athena.sheet_text`), only for sheets
  without one from ILIAS. It follows the sheet: gone or unclear there, gone here.

Sheets with neither have no deadline ("deadline unknown").
"""

import datetime as dt
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from athena.db.models import DocumentPage, Event, File, Item, ItemKind, Module, Source
from athena.indexer import sheet_number
from athena.sheet_text import printed_due_date, sheet_files

if TYPE_CHECKING:
    from athena.ilias.exercises import ExerciseDeadline

ILIAS = "ilias"
SHEET = "sheet"


@dataclass
class DeadlineReport:
    from_ilias: int = 0
    from_sheet: int = 0
    changed: list[str] = field(default_factory=list)
    unmatched: list[str] = field(default_factory=list)
    """ILIAS assignments whose title names no sheet number."""
    unknown_crawlers: list[str] = field(default_factory=list)
    """Saved pages of crawlers that belong to no module (e.g. a removed one): ignored."""


async def _update(
    session: AsyncSession,
    item: Item,
    module: Module,
    due_at: dt.datetime | None,
    source: str | None,
    report: DeadlineReport,
) -> None:
    if item.due_at == due_at and item.due_source == source:
        return
    label = f"{module.key}#{item.number}"
    new = due_at.isoformat() if due_at else None
    session.add(
        Event(
            source=Source.CRAWLER,
            action="deadline_changed",
            entity="item",
            entity_id=str(item.id),
            data={
                "sheet": label,
                "old": item.due_at.isoformat() if item.due_at else None,
                "new": new,
                "source": source,
            },
        )
    )
    item.due_at, item.due_source = due_at, source
    report.changed.append(f"{label}: {new} ({source})" if new else f"{label}: none")


async def _sheet(session: AsyncSession, module: Module, number: int, title: str) -> Item:
    item = await session.scalar(
        select(Item).where(
            Item.module_id == module.id,
            Item.kind == ItemKind.EXERCISE_SHEET,
            Item.number == number,
        )
    )
    if item is None:
        item = Item(
            module_id=module.id,
            kind=ItemKind.EXERCISE_SHEET,
            number=number,
            title=title,
            source=Source.CRAWLER,
        )
        session.add(item)
        await session.flush()
    return item


async def apply_deadlines(
    session: AsyncSession,
    exercise_deadlines: "list[ExerciseDeadline]",
    crawler_modules: dict[str, str],
) -> DeadlineReport:
    """Set sheet deadlines from ILIAS assignments and commit.

    `crawler_modules` maps PFERD crawler names to module keys. An assignment
    for a sheet athena hasn't indexed yet creates the sheet. If several assignments name
    the same sheet (e.g. "Blatt 7" in both ILIAS courses of a module), the latest
    deadline counts.
    """
    report = DeadlineReport()
    modules = {m.key: m for m in (await session.scalars(select(Module))).all()}

    latest: dict[tuple[str, int], tuple[Module, ExerciseDeadline]] = {}
    for d in exercise_deadlines:
        key = crawler_modules.get(d.crawler)
        module = modules.get(key) if key else None
        if key is None or module is None:
            if d.crawler not in report.unknown_crawlers:
                report.unknown_crawlers.append(d.crawler)
            continue
        number = sheet_number(d.title)
        if number is None:
            report.unmatched.append(f"{d.crawler}: {d.title}")
            continue
        report.from_ilias += 1
        current = latest.get((key, number))
        if current is None or d.due_at > current[1].due_at:
            latest[key, number] = (module, d)

    for (_, number), (module, d) in latest.items():
        item = await _sheet(session, module, number, d.title)
        await _update(session, item, module, d.due_at, ILIAS, report)

    await session.commit()
    return report


async def apply_sheet_deadlines(
    session: AsyncSession, tz: ZoneInfo, report: DeadlineReport
) -> DeadlineReport:
    """Set the deadlines of sheets without one from ILIAS to the date printed on them and
    commit. Runs after `apply_deadlines` and needs the extracted text."""
    rows = await session.execute(
        select(Item, Module)
        .join(Module, Module.id == Item.module_id)
        .where(Item.kind == ItemKind.EXERCISE_SHEET, Item.due_source.is_distinct_from(ILIAS))
        .order_by(Module.key, Item.number)
    )
    for item, module in rows.all():
        first_pages = await session.execute(
            select(File.path, DocumentPage.text)
            .outerjoin(DocumentPage, (DocumentPage.file_id == File.id) & (DocumentPage.page == 1))
            .where(File.item_id == item.id)
            .order_by(File.path)
        )
        pages = {path: text or "" for path, text in first_pages.all()}
        due_at = printed_due_date([pages[p] for p in sheet_files(pages)], tz)
        if due_at is not None:
            report.from_sheet += 1
        await _update(session, item, module, due_at, SHEET if due_at else None, report)
    await session.commit()
    return report
