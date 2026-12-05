"""Own submissions: files the user uploaded to an ILIAS exercise, and manual marks.

PFERD downloads them into submission folders (`…/Submission/Blatt01_Tut13.pdf`). They
are not course material, but they prove that a sheet was handed in:

- `apply_submissions` marks the sheet they belong to as submitted (never the reverse),
- search leaves them out unless asked (`SUBMISSION_PATH_SQL`).

`Item.submitted` has two sources, with this precedence:

1. An ILIAS submission wins. Every crawl runs `apply_submissions`, which sets every sheet
   with a submission file to submitted, whatever was marked before.
2. A manual mark (`mark_submitted`, the web app's sheets page) holds until then. A
   sheet marked "submitted" by hand stays so (crawls never reset it); a sheet marked
   "not submitted" stays so until a crawl finds an ILIAS submission for it.

So a sheet that has an ILIAS submission can't be marked "not submitted" (the next crawl
would undo it): `mark_submitted` refuses that.
"""

import re
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from athena.db.models import Event, File, Item, ItemKind, Module, Source

_FOLDER = r"submissions?|abgaben?|meine\s+abgaben?"
_SUBMISSION_FOLDER = re.compile(rf"^(?:{_FOLDER})$", re.IGNORECASE)
SUBMISSION_PATH_SQL = rf"(^|/)({_FOLDER.replace(r'\s+', ' ')})/"
"""Postgres regex (case-insensitive, `~*`) for paths inside a submission folder."""


def is_submission(path: str) -> bool:
    """True for files inside a submission folder (`Submission/`, `Abgaben/`, ...)."""
    return any(_SUBMISSION_FOLDER.match(part.strip()) for part in path.split("/")[:-1])


@dataclass
class SubmissionReport:
    marked: list[str] = field(default_factory=list)
    """Sheets newly marked as submitted."""
    unmatched: list[str] = field(default_factory=list)
    """Submitted files whose sheet could not be determined."""


async def apply_submissions(session: AsyncSession) -> SubmissionReport:
    """Mark sheets with an own submission file as submitted; commit."""
    report = SubmissionReport()
    files = (
        await session.scalars(select(File).where(File.path.op("~*")(SUBMISSION_PATH_SQL)))
    ).all()
    for file in files:
        if not is_submission(file.path):
            continue
        if file.item_id is None:
            report.unmatched.append(file.path)
            continue
        item = await session.get(Item, file.item_id)
        if item is None or item.submitted:
            continue
        module = await session.get(Module, item.module_id)
        item.submitted = True
        label = f"{module.key}#{item.number}" if module else str(item.id)
        session.add(
            Event(
                source=Source.CRAWLER,
                action="sheet_submitted",
                entity="item",
                entity_id=str(item.id),
                data={"sheet": label, "file": file.path},
            )
        )
        report.marked.append(label)
    await session.commit()
    return report


class SubmissionError(ValueError):
    """A manual mark that can't be made (message in German, for the web app)."""


async def ilias_submitted(session: AsyncSession) -> set[int]:
    """Ids of the sheets that have an own submission file from ILIAS."""
    rows = await session.execute(
        select(File.path, File.item_id).where(
            File.path.op("~*")(SUBMISSION_PATH_SQL), File.item_id.is_not(None)
        )
    )
    return {item_id for path, item_id in rows.all() if item_id and is_submission(path)}


async def mark_submitted(
    session: AsyncSession, item_id: int, submitted: bool, source: Source = Source.WEB
) -> Item:
    """Mark an exercise sheet as submitted or not submitted by hand and commit.

    Logs a `sheet_marked` event. Refuses "not submitted" for a sheet with an ILIAS
    submission (it wins at the next crawl, see the module docstring). Marking a sheet
    with the state it has already changes and logs nothing.
    """
    # locked until the commit: a crawl's `apply_submissions` (or a second click) waits,
    # so the check below still holds when the mark is written
    item = await session.get(Item, item_id, with_for_update=True)
    if item is None or item.kind != ItemKind.EXERCISE_SHEET:
        raise SubmissionError("Dieses Blatt gibt es nicht (mehr).")
    if not submitted and item_id in await ilias_submitted(session):
        raise SubmissionError(
            "Für dieses Blatt liegt in ILIAS eine Abgabe vor. Die gilt: der nächste Crawl "
            "würde es wieder als abgegeben markieren."
        )
    if bool(item.submitted) == submitted:
        await session.commit()  # release the lock
        return item
    module = await session.get(Module, item.module_id)
    item.submitted = submitted
    label = f"{module.key}#{item.number}" if module else str(item.id)
    session.add(
        Event(
            source=source,
            action="sheet_marked",
            entity="item",
            entity_id=str(item.id),
            data={"sheet": label, "submitted": submitted},
        )
    )
    await session.commit()
    return item
