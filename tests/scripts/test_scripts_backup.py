"""Rotation of backup/backup.sh (GNU date here; busybox date in the container is
covered by the E2E backup test)."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / "backup" / "backup.sh"

pytestmark = pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")


def run(*args: str, backup_dir: Path, today: str) -> subprocess.CompletedProcess:
    env = os.environ | {"BACKUP_DIR": str(backup_dir), "BACKUP_TODAY": today}
    return subprocess.run(
        ["sh", str(SCRIPT), *args], env=env, capture_output=True, text=True, check=False
    )


def test_rotation_keeps_a_week_and_sundays_for_five_weeks(tmp_path):
    days = [
        "2026-11-11",  # today (Wednesday)
        "2026-11-04",  # 7 days old: kept
        "2026-11-03",  # 8 days old, Tuesday: deleted
        "2026-11-01",  # Sunday, 10 days: kept
        "2026-10-07",  # 35 days, Wednesday: deleted
        "2026-10-11",  # Sunday, 31 days: kept
        "2026-10-04",  # Sunday, 38 days: deleted
        "2026-11-02-pre-0.2.0",  # labelled, 9 days, Monday: deleted like the others
        "2026-11-10-pre-0.3.0",  # labelled, 1 day: kept
    ]
    for day in days:
        (tmp_path / f"athena-{day}.dump").write_bytes(b"x")
    (tmp_path / "athena-broken.dump").write_bytes(b"x")  # not a date: left alone
    (tmp_path / "notes.txt").write_text("not a backup")

    result = run("rotate", backup_dir=tmp_path, today="2026-11-11")
    assert result.returncode == 0, result.stderr
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "athena-2026-10-11.dump",
        "athena-2026-11-01.dump",
        "athena-2026-11-04.dump",
        "athena-2026-11-10-pre-0.3.0.dump",
        "athena-2026-11-11.dump",
        "athena-broken.dump",
        "notes.txt",
    ]


def test_rotation_with_no_backups(tmp_path):
    assert run("rotate", backup_dir=tmp_path, today="2026-11-11").returncode == 0


def test_failed_backup_exits_non_zero(tmp_path):
    """pg_dump missing or the database unreachable: no file, exit code 1."""
    env_path = {"PATH": str(tmp_path / "empty-bin") + os.pathsep + "/bin"}
    (tmp_path / "empty-bin").mkdir()
    env = os.environ | env_path | {"BACKUP_DIR": str(tmp_path / "b"), "PGHOST": "127.0.0.1"}
    env["PGPORT"] = "1"
    result = subprocess.run(
        ["sh", str(SCRIPT), "once"], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 1
    assert not list((tmp_path / "b").glob("*.dump"))
    assert not list((tmp_path / "b").glob("*.tmp"))


def test_usage(tmp_path):
    assert run("nonsense", backup_dir=tmp_path, today="2026-11-11").returncode == 2


def test_uploads_are_copied(tmp_path):
    """Added files only; the copy keeps files deleted in athena. pg_dump and psql are stubs."""
    bin_dir, files, backups = tmp_path / "bin", tmp_path / "files", tmp_path / "b"
    exams = files / "_uploads" / "os" / "Altklausuren"
    exams.mkdir(parents=True)
    bin_dir.mkdir()
    dump = '#!/bin/sh\nfor a; do case "$a" in --file=*) echo x > "${a#--file=}";; esac; done\n'
    (bin_dir / "pg_dump").write_text(dump)
    (bin_dir / "psql").write_text(f'#!/bin/sh\necho "$*" >> {tmp_path}/psql.log\n')
    for stub in bin_dir.iterdir():
        stub.chmod(0o755)
    env = os.environ | {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "BACKUP_DIR": str(backups),
        "FILES_DIR": str(files),
    }

    def once() -> int:
        return subprocess.run(
            ["sh", str(SCRIPT), "once"], env=env, capture_output=True, check=False
        ).returncode

    (exams / "a.pdf").write_bytes(b"a")
    assert once() == 0
    (exams / "a.pdf").unlink()
    (exams / "b.pdf").write_bytes(b"b")
    assert once() == 0
    copied = backups / "uploads" / "os" / "Altklausuren"
    assert sorted(p.name for p in copied.iterdir()) == ["a.pdf", "b.pdf"]
    assert "'ok', true" in (tmp_path / "psql.log").read_text()

    shutil.rmtree(backups / "uploads")
    (backups / "uploads").write_text("in the way")
    assert once() == 1
    assert "could not copy the uploaded files" in (tmp_path / "psql.log").read_text()
