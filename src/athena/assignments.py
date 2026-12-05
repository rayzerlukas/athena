"""Open exercise sheets.

Used by the connector and the status page. All times are timezone-aware; "now" is
passed in so the functions are easy to test.
"""

import datetime as dt
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from athena.db.models import File, Item, ItemKind, Module


@dataclass(frozen=True)
class OpenSheet:
    module: str
    module_name: str
    number: int | None
    due_at: dt.datetime | None
    files: int
    item_id: int = 0
    overdue: bool = False


async def open_sheets(
    session: AsyncSession,
    now: dt.datetime,
    max_age_days: int = 14,
    include_overdue: bool = False,
) -> list[OpenSheet]:
    """Exercise sheets that still need work. Shared by the status page and the connector.

    A sheet is open if it is not submitted and
    - it has an ILIAS deadline that is not over (or `include_overdue`; then marked
      `overdue`), or
    - it has no deadline ("deadline unknown") and appeared at most `max_age_days` ago.
    Sorted by deadline (unknown last), then module and number.
    """
    files = (
        select(func.count(File.id)).where(File.item_id == Item.id).correlate(Item).scalar_subquery()
    )
    stmt = (
        select(Item, Module, files)
        .join(Module, Module.id == Item.module_id)
        .where(Item.kind == ItemKind.EXERCISE_SHEET, Item.submitted.is_not(True))
        .order_by(Item.due_at.asc().nulls_last(), Module.key, Item.number)
    )
    cutoff = now - dt.timedelta(days=max_age_days)
    result = []
    for item, module, n_files in (await session.execute(stmt)).all():
        if item.due_at is None:
            if item.created_at < cutoff:
                continue
            overdue = False
        else:
            overdue = item.due_at < now
            if overdue and not include_overdue:
                continue
        result.append(
            OpenSheet(
                module.key,
                module.name,
                item.number,
                item.due_at,
                n_files,
                item_id=item.id,
                overdue=overdue,
            )
        )
    return result
