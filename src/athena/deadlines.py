"""Exercise-sheet deadlines from ILIAS.

A sheet's deadline comes only from its ILIAS exercise assignment
(`ilias.exercises.read_exercise_deadlines`, `items.due_source = "ilias"`). Sheets whose
assignment gives no deadline have none ("deadline unknown").
"""

import datetime as dt
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from athena.db.models import Event, Item, ItemKind, Module, Source
from athena.indexer import sheet_number

if TYPE_CHECKING:
    from athena.ilias.exercises import ExerciseDeadline

ILIAS = "ilias"
"""The only value of `items.due_source`."""


@dataclass
class DeadlineReport:
    from_ilias: int = 0
    changed: list[str] = field(default_factory=list)
    unmatched: list[str] = field(default_factory=list)
    """ILIAS assignments whose title names no sheet number."""
    unknown_crawlers: list[str] = field(default_factory=list)
    """Saved pages of crawlers that belong to no module (e.g. a removed one): ignored."""


async def _update(
    session: AsyncSession, item: Item, module: Module, due_at: dt.datetime, report: DeadlineReport
) -> None:
    if item.due_at == due_at and item.due_source == ILIAS:
        return
    label = f"{module.key}#{item.number}"
    session.add(
        Event(
            source=Source.CRAWLER,
            action="deadline_changed",
            entity="item",
            entity_id=str(item.id),
            data={
                "sheet": label,
                "old": item.due_at.isoformat() if item.due_at else None,
                "new": due_at.isoformat(),
                "source": ILIAS,
            },
        )
    )
    item.due_at, item.due_source = due_at, ILIAS
    report.changed.append(f"{label}: {due_at.isoformat()}")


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
        await _update(session, item, module, d.due_at, report)

    await session.commit()
    return report
