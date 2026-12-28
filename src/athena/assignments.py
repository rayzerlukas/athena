"""Open and finished exercise sheets.

A sheet is **finished** as soon as its submission was found in ILIAS or its deadline has
passed, whichever comes first; until then it is **open**. Without a deadline it counts as
finished `max_age_days` after it appeared (`ATHENA_OPEN_SHEET_MAX_AGE_DAYS`): some
sheets have no deadline that athena can read, and old ones must not pile up. Nobody marks
sheets by hand. The connector and the web app both use this rule. All times are
timezone-aware; "now" is passed in so the functions are easy to test.
"""

import datetime as dt
from dataclasses import dataclass

from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from athena.db.models import File, Item, ItemKind, Module

DEFAULT_MAX_AGE_DAYS = 14


def is_finished(item: Item, now: dt.datetime, max_age_days: int) -> bool:
    if item.submitted:
        return True
    if item.due_at is not None:
        return item.due_at < now
    return item.created_at < now - dt.timedelta(days=max_age_days)


def sheet_is_open(now: dt.datetime, max_age_days: int) -> ColumnElement[bool]:
    """The same rule as a SQL condition on `Item`: an exercise sheet that is not finished."""
    return and_(
        Item.kind == ItemKind.EXERCISE_SHEET,
        Item.submitted.is_not(True),
        or_(
            Item.due_at >= now,
            and_(
                Item.due_at.is_(None),
                Item.created_at >= now - dt.timedelta(days=max_age_days),
            ),
        ),
    )


@dataclass(frozen=True)
class OpenSheet:
    module: str
    module_name: str
    number: int | None
    due_at: dt.datetime | None
    files: int
    item_id: int = 0


async def open_sheets(
    session: AsyncSession, now: dt.datetime, max_age_days: int = DEFAULT_MAX_AGE_DAYS
) -> list[OpenSheet]:
    """The open sheets, sorted by deadline (unknown last), then module and number."""
    files = (
        select(func.count(File.id)).where(File.item_id == Item.id).correlate(Item).scalar_subquery()
    )
    stmt = (
        select(Item, Module, files)
        .join(Module, Module.id == Item.module_id)
        .where(sheet_is_open(now, max_age_days))
        .order_by(Item.due_at.asc().nulls_last(), Module.key, Item.number)
    )
    return [
        OpenSheet(module.key, module.name, item.number, item.due_at, n_files, item_id=item.id)
        for item, module, n_files in (await session.execute(stmt)).all()
    ]
