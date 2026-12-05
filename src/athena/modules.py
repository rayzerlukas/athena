"""Manage modules: the courses athena crawls (`athena modules list|add|remove`).

A module is a key (`os`, also its folder below the data directory), a name and one or
more ILIAS course refs. At the start of a semester the old modules are removed and the
new ones added. Removing a module deletes its files, pages, outline and sheets from the
database and its downloaded files from disk; events stay as a log.
"""

import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from athena.db.models import Event, File, Item, Module, Source
from athena.ilias.exercises import DUMP_DIR

KEY_PATTERN = r"[a-z0-9][a-z0-9_-]{0,63}"
_KEY_RE = re.compile(rf"^{KEY_PATTERN}$")


class ModuleError(ValueError):
    """A module command that cannot be carried out (message for the user)."""


def validate_key(key: str) -> str:
    """The key if it is valid: lowercase letters, digits, `-` and `_`, starting with a
    letter or digit, at most 64 characters."""
    if not _KEY_RE.fullmatch(key):
        raise ModuleError(
            f"invalid module key {key!r}: use lowercase letters, digits, '-' and '_' "
            "(starting with a letter or digit, at most 64 characters)"
        )
    return key


def module_dir(data_dir: Path, key: str) -> Path:
    """The module's download directory; never outside `data_dir`."""
    root = data_dir.resolve()
    path = (root / validate_key(key)).resolve()
    if path.parent != root:  # e.g. a symlink pointing elsewhere
        raise ModuleError(f"the folder of module {key!r} is not inside {root}")
    return path


@dataclass(frozen=True)
class ModuleSummary:
    key: str
    name: str
    ilias_refs: list[int]
    files: int
    sheets: int


async def list_modules(session: AsyncSession) -> list[ModuleSummary]:
    files = select(func.count(File.id)).where(File.module_id == Module.id).scalar_subquery()
    sheets = select(func.count(Item.id)).where(Item.module_id == Module.id).scalar_subquery()
    rows = await session.execute(select(Module, files, sheets).order_by(Module.key))
    return [
        ModuleSummary(m.key, m.name, list(m.ilias_refs), n_files, n_sheets)
        for m, n_files, n_sheets in rows.all()
    ]


async def get_summary(session: AsyncSession, key: str) -> ModuleSummary:
    for summary in await list_modules(session):
        if summary.key == key:
            return summary
    raise ModuleError(f"no module {key!r}")


async def add_module(
    session: AsyncSession, key: str, ilias_refs: list[int], name: str | None = None
) -> Module:
    """Add a module and commit. `name` defaults to the key."""
    validate_key(key)
    if not ilias_refs:
        raise ModuleError("give at least one ILIAS ref")
    if any(ref <= 0 for ref in ilias_refs):
        raise ModuleError("ILIAS refs are positive numbers (ref_id from the course URL)")
    refs = list(dict.fromkeys(ilias_refs))  # drop duplicates, keep the order
    if await session.scalar(select(Module.id).where(Module.key == key)) is not None:
        raise ModuleError(f"module {key!r} exists already; remove it first")
    module = Module(key=key, name=(name or "").strip() or key, ilias_refs=refs)
    session.add(module)
    await session.flush()
    session.add(
        Event(
            source=Source.MANUAL,
            action="module_added",
            entity="module",
            entity_id=key,
            data={"key": key, "name": module.name, "ilias_refs": refs},
        )
    )
    await session.commit()
    return module


async def remove_module(session: AsyncSession, key: str, data_dir: Path) -> ModuleSummary:
    """Delete the module with its files, pages, outline and sheets, commit, then delete
    its download directory (and PFERD's saved pages of its courses)."""
    folder = module_dir(data_dir, key)
    summary = await get_summary(session, key)
    module_id = select(Module.id).where(Module.key == key).scalar_subquery()
    # pages and outline go with their files, sheets with their module (ON DELETE CASCADE)
    no_sync = {"synchronize_session": False}
    await session.execute(
        delete(File).where(File.module_id == module_id), execution_options=no_sync
    )
    await session.execute(delete(Module).where(Module.key == key), execution_options=no_sync)
    session.add(
        Event(
            source=Source.MANUAL,
            action="module_removed",
            entity="module",
            entity_id=key,
            data={
                "key": key,
                "name": summary.name,
                "ilias_refs": summary.ilias_refs,
                "files": summary.files,
                "sheets": summary.sheets,
            },
        )
    )
    await session.commit()

    shutil.rmtree(folder, ignore_errors=True)
    dumps = data_dir.resolve() / DUMP_DIR
    for crawler in (key, *(f"{key}-{ref}" for ref in summary.ilias_refs)):
        shutil.rmtree(dumps / crawler, ignore_errors=True)
    return summary
