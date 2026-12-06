"""Read and write the env file named by `ATHENA_ENV_FILE` (live configuration).

The web app stores secrets and a few settings in this file, never in the database
(docs/reference.md#live-settings). The format is the one python-dotenv reads
(pydantic-settings uses it), so `Settings.load()` sees exactly what `read()` returns.

- `read()` returns the values in the file; a missing file is empty.
- `update({key: value})` sets keys (`None` removes them) and keeps every other line,
  comments, blank lines and unknown keys, byte for byte. New keys are appended.
- Writes are atomic (temporary file in the same directory, `os.replace`): a reader sees
  the old or the new file, never half of it. The file always has mode 600.
- Values are written single-quoted, so `$`, `#`, quotes and spaces in passwords stay
  literal. Line breaks and `${` are refused: python-dotenv expands `${VAR}` even in
  single quotes and has no way to escape it.
"""

import contextlib
import io
import os
import re
import stat
import tempfile
import threading
from collections.abc import Collection, Mapping
from pathlib import Path

from dotenv import dotenv_values
from dotenv.parser import parse_stream

ENV_FILE_VARIABLE = "ATHENA_ENV_FILE"
MODE = 0o600
_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_lock = threading.Lock()
"""Serialises read-modify-write cycles within one process (the web process is the only
writer)."""


class EnvFileError(Exception):
    """The env file is not configured, or a key or value can't be written."""


def path() -> Path | None:
    """The env file named by `ATHENA_ENV_FILE`, or None if the variable is not set."""
    value = os.environ.get(ENV_FILE_VARIABLE)
    return Path(value) if value else None


def _resolve(file: Path | None) -> Path:
    file = file or path()
    if file is None:
        raise EnvFileError(f"{ENV_FILE_VARIABLE} is not set: there is no file to write to")
    return file


def read(file: Path | None = None) -> dict[str, str]:
    """Values in the env file (default: `ATHENA_ENV_FILE`); `{}` if there is none.

    Keys without a value (`KEY`) are left out; `KEY=` reads as an empty string (settings
    treat it as not set). Tightens the mode to 600 if the file is readable by others.
    """
    file = file or path()
    if file is None or not file.is_file():
        return {}
    _restrict(file)
    return {k: v for k, v in dotenv_values(file, encoding="utf-8").items() if v is not None}


def _restrict(file: Path) -> None:
    """Best effort: a file we can't chmod (another owner) is still read."""
    with contextlib.suppress(OSError):
        if stat.S_IMODE(file.stat().st_mode) != MODE:
            file.chmod(MODE)


def quote(value: str) -> str:
    """`value` as a single-quoted dotenv value (`\\` and `'` escaped).

    python-dotenv expands `${VAR}` even in single quotes and has no escape for it, so such
    values are refused, like line breaks.
    """
    if any(c in value for c in "\r\n\0"):
        raise EnvFileError("values must not contain line breaks")
    if "${" in value:
        raise EnvFileError("values must not contain '${' (the env file would expand it)")
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def update(
    changes: Mapping[str, str | None],
    file: Path | None = None,
    *,
    allowed: Collection[str],
) -> None:
    """Set the keys in `changes` (`None` removes a key) and write the file atomically.

    Only keys in `allowed` may be written (the web app goes through
    `live_config.save`, which allows the live settings only). The first line of a key is
    replaced in place, later duplicates are dropped (dotenv would let the last one win),
    keys not in the file are appended. Everything else stays as it was. The file is
    created if missing, always with mode 600; a symlink is followed, so its target is
    updated. `EnvFileError` for refused keys or values and for files that can't be
    written.
    """
    file = Path(os.path.realpath(_resolve(file)))
    for key, value in changes.items():
        if key not in allowed or not _KEY.fullmatch(key):
            raise EnvFileError(f"key {key!r} can't be written")
        if value is not None:
            quote(value)  # validate before touching the file
    with _lock:
        try:
            original = file.read_bytes().decode("utf-8") if file.exists() else ""
            _write_atomic(file, _render(original, changes))
        except OSError as e:
            raise EnvFileError(
                f"can't write {file} ({e.strerror or type(e).__name__}): its directory must "
                "be writable by athena (uid 1000 in the containers)"
            ) from e


def _render(original: str, changes: Mapping[str, str | None]) -> str:
    out: list[str] = []
    done: set[str] = set()
    for binding in parse_stream(io.StringIO(original)):
        line = binding.original.string
        key = binding.key
        if key is None or key not in changes:
            out.append(line)
            continue
        if key not in done and changes[key] is not None:
            newline = line[len(line.rstrip("\r\n")) :] or "\n"
            out.append(f"{key}={quote(changes[key] or '')}{newline}")
        done.add(key)
    text = "".join(out)
    missing = [k for k, v in changes.items() if k not in done and v is not None]
    if missing and text and not text.endswith("\n"):
        text += "\n"
    return text + "".join(f"{k}={quote(changes[k] or '')}\n" for k in missing)


def _write_atomic(file: Path, text: str) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=file.parent, prefix=f".{file.name}.", suffix=".tmp")
    try:
        os.fchmod(fd, MODE)
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, file)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    with contextlib.suppress(OSError):  # make the rename durable (not on every platform)
        dir_fd = os.open(file.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
