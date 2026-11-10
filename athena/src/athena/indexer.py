"""Index downloaded files into the database.

Walks `<data_dir>/<semester>/<module>/**`, records every file with its hash and
links it to the module. New and changed files are logged as events. Files that
look like exercise sheets ("Blatt 05.pdf", "uebungsblatt_5_loesung.pdf",
"Sheet 3.pdf", ...) are attached to an `exercise_sheet` item with that number,
which is created if needed. Hidden files (PFERD's state) are ignored; files
that disappear on disk stay in the database.
"""

import hashlib
import mimetypes
import re
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from athena.db.models import Event, File, Item, ItemKind, Module, Source

_SHEET_RE = re.compile(
    r"(?<![a-zäöüß])(?:übungsblatt|uebungsblatt|übung|uebung|blatt|sheet|exercise|assignment|ex|ü|ue)"
    r"[\s_\-.]*(?:nr\.?|no\.?)?[\s_\-]*0*(\d{1,2})(?!\d)",
    re.IGNORECASE,
)
_SOLUTION_RE = re.compile(r"lösung|loesung|solution|musterlösung|sol\b", re.IGNORECASE)


def sheet_number(filename: str) -> int | None:
    """Exercise sheet number from a file name, or None."""
    match = _SHEET_RE.search(Path(filename).stem)
    return int(match.group(1)) if match else None


def is_solution(filename: str) -> bool:
    return bool(_SOLUTION_RE.search(Path(filename).stem))


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _visible_files(root: Path) -> list[Path]:
    return sorted(
        p
        for p in root.rglob("*")
        if p.is_file() and not any(part.startswith(".") for part in p.relative_to(root).parts)
    )


@dataclass
class IndexReport:
    added: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    sheets_created: list[str] = field(default_factory=list)
    unknown_dirs: list[str] = field(default_factory=list)

    @property
    def changed_anything(self) -> bool:
        return bool(self.added or self.changed or self.sheets_created)


async def _sheet_item(
    session: AsyncSession, module: Module, number: int, report: IndexReport
) -> Item:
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
            title=f"{module.name} sheet {number}",
            source=Source.CRAWLER,
        )
        session.add(item)
        await session.flush()
        report.sheets_created.append(f"{module.semester_id}/{module.key}#{number}")
    return item


async def index_files(session: AsyncSession, data_dir: Path) -> IndexReport:
    """Index everything below `data_dir` and commit."""
    report = IndexReport()
    modules = {(m.semester_id, m.key): m for m in (await session.scalars(select(Module))).all()}
    known = {f.path: f for f in (await session.scalars(select(File))).all()}

    if data_dir.is_dir():
        for sem_dir in sorted(p for p in data_dir.iterdir() if p.is_dir()):
            for mod_dir in sorted(p for p in sem_dir.iterdir() if p.is_dir()):
                if mod_dir.name.startswith(".") or sem_dir.name.startswith("."):
                    continue
                module = modules.get((sem_dir.name, mod_dir.name))
                if module is None:
                    report.unknown_dirs.append(f"{sem_dir.name}/{mod_dir.name}")
                    continue
                for path in _visible_files(mod_dir):
                    await _index_file(session, data_dir, path, module, known, report)

    if report.changed_anything:
        session.add(
            Event(
                source=Source.CRAWLER,
                action="files_indexed",
                data={
                    "added": report.added,
                    "changed": report.changed,
                    "sheets_created": report.sheets_created,
                },
            )
        )
    await session.commit()
    return report


async def _index_file(
    session: AsyncSession,
    data_dir: Path,
    path: Path,
    module: Module,
    known: dict[str, File],
    report: IndexReport,
) -> None:
    rel = path.relative_to(data_dir).as_posix()
    digest = sha256_of(path)
    size = path.stat().st_size
    existing = known.get(rel)

    if existing is not None and existing.sha256 == digest:
        return

    number = sheet_number(path.name)
    item_id = None
    if number is not None:
        item_id = (await _sheet_item(session, module, number, report)).id

    if existing is None:
        file = File(
            module_id=module.id,
            item_id=item_id,
            path=rel,
            sha256=digest,
            size_bytes=size,
            mime_type=mimetypes.guess_type(path.name)[0],
        )
        session.add(file)
        known[rel] = file
        report.added.append(rel)
    else:
        existing.sha256 = digest
        existing.size_bytes = size
        existing.item_id = existing.item_id or item_id
        report.changed.append(rel)
