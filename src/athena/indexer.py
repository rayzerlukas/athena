"""Index downloaded files into the database.

Walks `<data_dir>/<module>/**`, records every file with its hash and
links it to the module. New and changed files are logged as events. Files that
belong to an exercise sheet are attached to an `exercise_sheet` item with that
number, which is created if needed (see `sheet_number` for the rules). Hidden
files (PFERD's state) are ignored; files that disappear on disk stay in the
database. Uploads (`<data_dir>/_uploads/<module>/**`, see `athena.uploads`) are indexed
the same way, but are never exercise sheets.
"""

import hashlib
import mimetypes
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from athena.db.models import Event, File, Item, ItemKind, Module, Source

UPLOADS_DIR = "_uploads"
"""Folder of the files the user uploaded (`athena.uploads`), next to the modules' folders."""

_NUMBER = r"[\s_\-.]*(?:nr\.?|no\.?)?[\s_\-]*0*(\d{1,2})(?!\d)"
_NOT_IN_WORD = r"(?<![a-zäöüß])"
# Words that name a sheet on their own: `Blatt05`, `Übungsblatt 12`, `Assignment 2`,
# `asst01-templates`. Bare `Übung`/`UE` is not enough: `Übung 1 - Zahlendarstellung`
# are the slides of the exercise class, not a sheet.
_SHEET_RE = re.compile(
    rf"{_NOT_IN_WORD}(?:übungsblatt|uebungsblatt|aufgabenblatt|blatt|sheet|exercise"
    rf"|assignment|asst|ex){_NUMBER}",
    re.IGNORECASE,
)
# `loesung01.pdf`: the solution of sheet 1.
_SOLUTION_NUMBER_RE = re.compile(
    rf"{_NOT_IN_WORD}(?:musterlösung|musterloesung|lösung|loesung|solution){_NUMBER}",
    re.IGNORECASE,
)
# Inside a folder of sheets (`Übungsblätter/`) a bare number or `Übung 3` is enough.
_IN_SHEET_FOLDER_RE = re.compile(rf"^(?:übung|uebung|ü|ue)?{_NUMBER}", re.IGNORECASE)
_SHEET_FOLDER_RE = re.compile(
    r"^(?:übungsblätter|uebungsblaetter|übungsblaetter|aufgabenblätter|aufgabenblaetter"
    r"|blätter|blaetter|sheets|exercise[\s_\-]*sheets|exercises|assignments)$",
    re.IGNORECASE,
)
# Never a sheet, even inside a sheet folder: tutors' material, info sheets, exams.
_NOT_A_SHEET_RE = re.compile(
    rf"{_NOT_IN_WORD}(?:tutorial|tutorium|tutoren|merkblatt|klausur|probeklausur|exam)",
    re.IGNORECASE,
)
_SOLUTION_RE = re.compile(r"lösung|loesung|solution|lsg|sol(?![a-z])", re.IGNORECASE)
# Trailing extensions, also doubled ones (`Blatt 3.pdf.pdf`, `asst01-templates.tar.gz`).
_EXTENSIONS_RE = re.compile(r"(?:\.[a-z][a-z0-9]{0,4})+$", re.IGNORECASE)


def _stem(name: str) -> str:
    return _EXTENSIONS_RE.sub("", name) or name


def sheet_number(path: str) -> int | None:
    """Exercise sheet number of a file, or None.

    `path` is the file's path below the module directory (a bare file name works too).
    In this order:

    1. the file name names a sheet: `Blatt05.pdf`, `Übungsblatt 12.pdf`, `Sheet 7.pdf`,
       `asst01-templates.tar.gz`,
    2. the file name is a numbered solution: `loesung01.pdf`, `Lösung 3.pdf`,
    3. a folder names a sheet: `Übungsblatt 03/aufgabe.py` (innermost folder wins),
    4. the file sits directly in a sheet folder and its name is a number, optionally
       after `Übung`/`UE`: `Übungsblätter/03.pdf`, `Übungsblätter/UE04.pdf`.

    Tutors' material, info sheets and exams (`tutorial-03-…`, `tutoren03.pdf`,
    `Merkblatt-…`, `Klausur…`) are never sheets.
    """
    parts = PurePosixPath(unicodedata.normalize("NFC", path)).parts
    if not parts:
        return None
    *folders, name = parts
    stem = _stem(name)
    if _NOT_A_SHEET_RE.search(stem):
        return None
    if match := _SHEET_RE.search(stem) or _SOLUTION_NUMBER_RE.search(stem):
        return int(match.group(1))
    for folder in reversed(folders):
        if not _NOT_A_SHEET_RE.search(folder) and (match := _SHEET_RE.search(folder)):
            return int(match.group(1))
    in_sheet_folder = bool(folders) and bool(_SHEET_FOLDER_RE.match(folders[-1].strip()))
    if in_sheet_folder and (match := _IN_SHEET_FOLDER_RE.match(stem)):
        return int(match.group(1))
    return None


def is_solution(filename: str) -> bool:
    name = unicodedata.normalize("NFC", PurePosixPath(filename).name)
    return bool(_SOLUTION_RE.search(_stem(name)))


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
    reassigned: list[str] = field(default_factory=list)
    """Unchanged files whose sheet changed because the detection rules changed."""
    sheets_removed: list[str] = field(default_factory=list)
    """Sheets created by the crawler that no file belongs to any more."""
    unknown_dirs: list[str] = field(default_factory=list)

    @property
    def changed_anything(self) -> bool:
        return bool(
            self.added
            or self.changed
            or self.sheets_created
            or self.reassigned
            or self.sheets_removed
        )


@dataclass
class _Context:
    session: AsyncSession
    data_dir: Path
    known: dict[str, File]
    sheet_numbers: dict[int, int | None]
    """item id -> number for all exercise-sheet items."""
    report: IndexReport
    released: set[int] = field(default_factory=set)
    """Sheet items that lost a file in this run."""


async def _sheet_item(ctx: _Context, module: Module, number: int) -> Item:
    item = await ctx.session.scalar(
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
        ctx.session.add(item)
        await ctx.session.flush()
        ctx.sheet_numbers[item.id] = number
        ctx.report.sheets_created.append(f"{module.key}#{number}")
    return item


async def index_files(session: AsyncSession, data_dir: Path) -> IndexReport:
    """Index everything below `data_dir` and commit."""
    modules = {m.key: m for m in (await session.scalars(select(Module))).all()}
    sheets = await session.execute(
        select(Item.id, Item.number).where(Item.kind == ItemKind.EXERCISE_SHEET)
    )
    ctx = _Context(
        session=session,
        data_dir=data_dir,
        known={f.path: f for f in (await session.scalars(select(File))).all()},
        sheet_numbers={item_id: number for item_id, number in sheets.all()},
        report=IndexReport(),
    )
    report = ctx.report

    if data_dir.is_dir():
        for mod_dir in sorted(p for p in data_dir.iterdir() if p.is_dir()):
            if mod_dir.name.startswith(".") or mod_dir.name == UPLOADS_DIR:
                continue
            module = modules.get(mod_dir.name)
            if module is None:
                report.unknown_dirs.append(mod_dir.name)
                continue
            for path in _visible_files(mod_dir):
                await _index_file(ctx, path, mod_dir, module)
        # uploads of a deleted module stay on disk and wait until it is added again
        for key, module in sorted(modules.items()):
            for path in _visible_files(data_dir / UPLOADS_DIR / key):
                await _index_file(ctx, path, None, module)

    await _remove_orphaned_sheets(ctx, modules)
    if report.changed_anything:
        session.add(
            Event(
                source=Source.CRAWLER,
                action="files_indexed",
                data={
                    "added": report.added,
                    "changed": report.changed,
                    "sheets_created": report.sheets_created,
                    "reassigned": report.reassigned,
                    "sheets_removed": report.sheets_removed,
                },
            )
        )
    await session.commit()
    return report


async def _index_file(ctx: _Context, path: Path, mod_dir: Path | None, module: Module) -> None:
    """`mod_dir` is the folder the sheet rules look below; None: never a sheet."""
    rel = path.relative_to(ctx.data_dir).as_posix()
    try:
        digest, size = sha256_of(path), path.stat().st_size
    except FileNotFoundError:  # deleted in the web app since the folder was listed
        return
    existing = ctx.known.get(rel)

    # The sheet is re-evaluated for unchanged files too, so improved detection rules
    # also fix files that were indexed before.
    number = sheet_number(path.relative_to(mod_dir).as_posix()) if mod_dir else None
    current = ctx.sheet_numbers.get(existing.item_id) if existing and existing.item_id else None
    if existing is not None and existing.sha256 == digest and number == current:
        return

    item_id = None
    if number is not None:
        item_id = (await _sheet_item(ctx, module, number)).id

    if existing is None:
        file = File(
            module_id=module.id,
            item_id=item_id,
            path=rel,
            sha256=digest,
            size_bytes=size,
            mime_type=mimetypes.guess_type(path.name)[0],
        )
        ctx.session.add(file)
        ctx.known[rel] = file
        ctx.report.added.append(rel)
        return

    if existing.item_id != item_id:
        if existing.item_id is not None:
            ctx.released.add(existing.item_id)
        existing.item_id = item_id
        if existing.sha256 == digest:
            ctx.report.reassigned.append(rel)
    if existing.sha256 != digest:
        existing.sha256 = digest
        existing.size_bytes = size
        ctx.report.changed.append(rel)


async def _remove_orphaned_sheets(ctx: _Context, modules: dict[str, Module]) -> None:
    """Delete crawler-made sheets that lost their last file and are not submitted.

    They come from files that older detection rules took for sheets (e.g. the slides
    `Übung 1 - Zahlendarstellung.pdf`).
    """
    if not ctx.released:
        return
    await ctx.session.flush()
    keys = {m.id: m.key for m in modules.values()}
    for item_id in sorted(ctx.released):
        item = await ctx.session.get(Item, item_id)
        if item is None or item.source != Source.CRAWLER or item.submitted:
            continue
        files = await ctx.session.scalar(select(func.count(File.id)).where(File.item_id == item_id))
        if files == 0:
            await ctx.session.delete(item)
            ctx.report.sheets_removed.append(f"{keys[item.module_id]}#{item.number}")
