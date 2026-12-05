"""Modules managed in the database: `athena modules list|add|remove` (#72)."""

import asyncio

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import create_async_engine

from athena.app import _confirm, main
from athena.db.models import Base, DocumentPage, Event, File, Item, Module, OutlineEntry
from athena.extract import extract_pending
from athena.ilias.exercises import DUMP_DIR
from athena.indexer import index_files
from athena.modules import (
    ModuleError,
    add_module,
    list_modules,
    module_dir,
    remove_module,
    validate_key,
)


@pytest.mark.parametrize("key", ["os", "la2", "ti-1", "sw_eng", "0x"])
def test_valid_keys(key):
    assert validate_key(key) == key


@pytest.mark.parametrize(
    "key", ["", "OS", "../x", "a/b", ".hidden", "-x", "_x", "a b", "ö", "x" * 65, ".", ".."]
)
def test_invalid_keys(key, tmp_path):
    with pytest.raises(ModuleError, match="invalid module key"):
        validate_key(key)
    with pytest.raises(ModuleError):
        module_dir(tmp_path, key)


def test_module_dir_stays_inside_the_data_dir(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    assert module_dir(data, "os") == data.resolve() / "os"
    (tmp_path / "elsewhere").mkdir()
    (data / "evil").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(ModuleError, match="symlink"):
        module_dir(data, "evil")


async def test_remove_refuses_a_symlink_to_another_module(session, tmp_path):
    """Found in review: `data/os` -> `data/ti` passed the parent check, and removing os
    deleted ti's downloads."""
    data = tmp_path / "data"
    (data / "ti").mkdir(parents=True)
    (data / "ti" / "VL01.pdf").write_bytes(b"ti")
    (data / "os").symlink_to(data / "ti")
    await add_module(session, "os", [1])
    await add_module(session, "ti", [2])
    with pytest.raises(ModuleError, match="symlink"):
        await remove_module(session, "os", data)
    assert (data / "ti" / "VL01.pdf").is_file()
    assert [m.key for m in await list_modules(session)] == ["os", "ti"]


async def test_add_and_list(session):
    module = await add_module(session, "ti", [1, 2, 1])
    assert (module.key, module.name, module.ilias_refs) == ("ti", "ti", [1, 2])  # name = key
    await add_module(session, "os", [11], "  Betriebssysteme ")
    listed = await list_modules(session)
    assert [(m.key, m.name, m.ilias_refs, m.files, m.sheets) for m in listed] == [
        ("os", "Betriebssysteme", [11], 0, 0),
        ("ti", "ti", [1, 2], 0, 0),
    ]
    event = await session.scalar(select(Event).where(Event.action == "module_added").limit(1))
    assert event.source.value == "manual" and event.data["ilias_refs"] == [1, 2]

    with pytest.raises(ModuleError, match="exists already"):
        await add_module(session, "os", [12])
    with pytest.raises(ModuleError, match="at least one"):
        await add_module(session, "la", [])
    with pytest.raises(ModuleError, match="positive"):
        await add_module(session, "la", [0])
    with pytest.raises(ModuleError, match="invalid module key"):
        await add_module(session, "../la", [1])


async def test_remove_deletes_rows_and_downloads(session, tmp_path, pdf):
    data = tmp_path / "data"
    await add_module(session, "os", [11], "Betriebssysteme")
    await add_module(session, "la", [3, 4], "Lineare Algebra")
    for key in ("os", "la"):
        (data / key / "Übungsblätter").mkdir(parents=True)
        (data / key / "Übungsblätter" / "Blatt01.pdf").write_bytes(pdf([f"{key} Blatt 1"]))
        (data / key / "VL01.pdf").write_bytes(pdf([f"{key} Vorlesung"]))
    for crawler in ("os", "la.3", "la.4", "la-3"):
        (data / DUMP_DIR / crawler / "run").mkdir(parents=True)
    await index_files(session, data)
    await extract_pending(session, data)
    os_id = await session.scalar(select(Module.id).where(Module.key == "os"))
    os_file = await session.scalar(select(File.id).where(File.module_id == os_id).limit(1))
    session.add(
        OutlineEntry(file_id=os_file, position=0, level=1, title="x", first_page=1, last_page=1)
    )
    await session.commit()

    removal = await remove_module(session, "la", data)
    summary = removal.module
    assert removal.left_over == []

    assert (summary.key, summary.files, summary.sheets) == ("la", 2, 1)
    assert [m.key for m in await list_modules(session)] == ["os"]
    assert {f.path for f in (await session.scalars(select(File))).all()} == {
        "os/Übungsblätter/Blatt01.pdf",
        "os/VL01.pdf",
    }
    assert await session.scalar(select(func.count(DocumentPage.id))) == 2
    assert await session.scalar(select(func.count(Item.id))) == 1
    assert await session.scalar(select(func.count(OutlineEntry.id))) == 1
    assert not (data / "la").exists() and (data / "os").is_dir()
    # only the saved pages of la's crawlers go; `la-3` would be a module of its own
    assert sorted(p.name for p in (data / DUMP_DIR).iterdir()) == ["la-3", "os"]
    removed = await session.scalar(select(Event).where(Event.action == "module_removed"))
    assert removed.data["files"] == 2
    # events stay as a log
    assert await session.scalar(select(func.count(Event.id)).where(Event.action == "files_indexed"))

    with pytest.raises(ModuleError, match="no module 'la'"):
        await remove_module(session, "la", data)


# --- CLI ---------------------------------------------------------------


@pytest.fixture
def cli(migrated_db, tmp_path, monkeypatch):
    """Run `athena <args>` against the test database; returns (exit code, stdout, stderr)."""

    async def truncate() -> None:
        engine = create_async_engine(migrated_db)
        tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
        async with engine.begin() as conn:
            await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
        await engine.dispose()

    asyncio.run(truncate())
    monkeypatch.chdir(tmp_path)  # no .env
    monkeypatch.setenv("ATHENA_DATABASE_URL", migrated_db)
    monkeypatch.setenv("ATHENA_DATA_DIR", str(tmp_path / "data"))

    def run(capsys, *args: str) -> tuple[int, str, str]:
        with pytest.raises(SystemExit) as exit_info:
            main(list(args))
        out = capsys.readouterr()
        return exit_info.value.code or 0, out.out, out.err

    return run


def test_cli_add_list_remove(cli, capsys, tmp_path, monkeypatch):
    assert "no modules" in cli(capsys, "modules", "list")[1]
    code, out, _ = cli(capsys, "modules", "add", "os", "11", "12", "--name", "Betriebssysteme")
    assert code == 0 and "added os (Betriebssysteme)" in out
    code, _, err = cli(capsys, "modules", "add", "OS", "1")
    assert code == 1 and "invalid module key" in err
    code, out, _ = cli(capsys, "modules", "list")
    assert code == 0 and "os\tBetriebssysteme\tILIAS 11, 12\t0 files, 0 sheets" in out

    folder = tmp_path / "data" / "os"
    folder.mkdir(parents=True)
    (folder / "VL01.pdf").write_bytes(b"x")
    answers = iter(["n", "ja"])
    monkeypatch.setattr("sys.stdin", Terminal(True))
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    code, out, _ = cli(capsys, "modules", "remove", "os")
    assert code == 1 and "aborted" in out and folder.is_dir()
    code, out, _ = cli(capsys, "modules", "remove", "os")
    assert code == 0 and f"removed os and deleted {folder}" in out and not folder.exists()

    def no_input(_prompt):
        raise AssertionError("must not wait for input without a terminal")

    cli(capsys, "modules", "add", "la", "3")
    monkeypatch.setattr("sys.stdin", Terminal(False))
    monkeypatch.setattr("builtins.input", no_input)
    code, out, _ = cli(capsys, "modules", "remove", "la")
    assert code == 1 and "no terminal" in out
    assert cli(capsys, "modules", "remove", "la", "--yes")[0] == 0
    code, _, err = cli(capsys, "modules", "remove", "la", "--yes")
    assert code == 1 and "no module 'la'" in err

    # a folder that can't be deleted is reported
    cli(capsys, "modules", "add", "dt", "4")
    stuck = tmp_path / "data" / "dt"
    stuck.mkdir()
    monkeypatch.setattr("athena.modules.shutil.rmtree", lambda *_a, **_k: None)
    code, out, err = cli(capsys, "modules", "remove", "dt", "--yes")
    assert code == 0 and "removed dt\n" in out
    assert f"could not delete {stuck}" in err


def test_confirm_reads_the_answer_and_eof_is_no(monkeypatch):
    monkeypatch.setattr("sys.stdin", Terminal(True))
    monkeypatch.setattr("builtins.input", lambda _prompt: " Y ")
    assert _confirm("go?")

    def eof(_prompt):
        raise EOFError

    monkeypatch.setattr("builtins.input", eof)
    assert not _confirm("go?")


class Terminal:
    def __init__(self, tty: bool) -> None:
        self.tty = tty

    def isatty(self) -> bool:
        return self.tty
