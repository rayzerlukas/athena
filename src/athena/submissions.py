"""Own submissions: files the user uploaded to an ILIAS exercise.

PFERD downloads them into submission folders (`…/Submission/Blatt01_Tut13.pdf`). They
are not course material, but they prove that a sheet was handed in:

- `apply_submissions` marks the sheet they belong to as submitted (never the reverse),
  which finishes it (`athena.assignments`),
- search leaves them out unless asked (`SUBMISSION_PATH_SQL`).

Nothing else writes `Item.submitted`. Earlier versions let the user set it by hand in the
web app; sheets marked as submitted that way are kept as they are.
"""

import re
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from athena.db.models import Event, File, Item, Module, Source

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
