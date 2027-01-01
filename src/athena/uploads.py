"""Past exams the user uploads in the web app because ILIAS does not have them.

They live in `<data_dir>/_uploads/<module>/Altklausuren/`, apart from the downloads in
`<data_dir>/<module>/`: module keys can't start with `_`, so a crawl never writes there and
deleting a module keeps them (they can't be downloaded again; the backup service copies
them). The indexer reads them like downloads, but never takes them for exercise sheets.
"""

import contextlib
import os
import re
import secrets
import shutil
import unicodedata
from pathlib import Path
from typing import BinaryIO

from pypdf import PdfReader
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from athena.db.models import Event, File, Module, Source
from athena.indexer import UPLOADS_DIR, sha256_of
from athena.modules import validate_key

EXAMS_DIR = "Altklausuren"
"""Named like the folders in ILIAS, so Claude finds uploads the same way."""
TEMP_DIR = ".uploads-tmp"
"""Hidden, so never indexed; on the same file system, so the final rename is atomic."""

MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_NAME_BYTES = 200
_UNSAFE = re.compile(r'[\x00-\x1f\x7f<>:"|?*]')


class UploadError(ValueError):
    """A file that is not accepted (message for the user)."""


def exams_dir(data_dir: Path, key: str) -> Path:
    return data_dir / UPLOADS_DIR / validate_key(key) / EXAMS_DIR


def path_prefix(key: str) -> str:
    """Start of `files.path` for the uploads of a module."""
    return f"{UPLOADS_DIR}/{validate_key(key)}/"


def safe_name(filename: str) -> str:
    """The bare file name without characters that are unsafe in a path."""
    name = unicodedata.normalize("NFC", filename).replace("\\", "/").rsplit("/", 1)[-1]
    name = " ".join(_UNSAFE.sub(" ", name).split()).lstrip(". ")
    stem, dot, suffix = name.rpartition(".")
    if not dot or suffix.lower() != "pdf" or not stem.strip():
        raise UploadError("only PDF files")
    if len(name.encode()) > MAX_NAME_BYTES:
        raise UploadError("the file name is too long")
    return f"{stem.strip()}.pdf"


def _check_pdf(path: Path) -> None:
    size = path.stat().st_size
    if size > MAX_FILE_BYTES:
        raise UploadError(f"larger than {MAX_FILE_BYTES // 1024 // 1024} MB")
    with path.open("rb") as f:
        if b"%PDF-" not in f.read(1024):
            raise UploadError("not a PDF")
    try:
        reader = PdfReader(path)
        locked = reader.is_encrypted and not reader.decrypt("")
        pages = 0 if locked else len(reader.pages)
    except Exception as e:  # pypdf raises many types for broken files
        raise UploadError("the PDF is damaged") from e
    if locked:
        raise UploadError("the PDF is password-protected")
    if not pages:
        raise UploadError("the PDF has no pages")


def store(data_dir: Path, key: str, filename: str, source: BinaryIO, known: dict[str, str]) -> Path:
    """Check an uploaded file and move it into the module's uploads; never overwrites.

    `known` maps the hashes of the module's files to their paths; the new file is added.
    Blocking: call it in a thread."""
    name = safe_name(filename)
    folder = exams_dir(data_dir, key)
    target = folder / name
    temp_dir = data_dir / TEMP_DIR
    temp_dir.mkdir(parents=True, exist_ok=True)
    temp = temp_dir / secrets.token_hex(8)
    try:
        with temp.open("wb") as out:
            shutil.copyfileobj(source, out, 1 << 20)
            out.flush()
            os.fsync(out.fileno())
        _check_pdf(temp)
        digest = sha256_of(temp)
        if digest in known:
            raise UploadError(f"already there as {known[digest]}")
        if target.exists():
            raise UploadError("another file with this name is already there; rename it")
        folder.mkdir(parents=True, exist_ok=True)
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)
    known[digest] = target.relative_to(data_dir).as_posix()
    return target


def files_on_disk(data_dir: Path, key: str) -> dict[str, str]:
    """Hash -> path of the module's uploads, including those not indexed yet."""
    return {
        sha256_of(p): p.relative_to(data_dir).as_posix()
        for p in sorted(exams_dir(data_dir, key).glob("*.pdf"))
        if p.is_file()
    }


async def indexed(session: AsyncSession, key: str) -> list[File]:
    """The module's uploads in the database, by path."""
    rows = await session.scalars(
        select(File)
        .join(Module, Module.id == File.module_id)
        .where(Module.key == key, File.path.startswith(path_prefix(key), autoescape=True))
        .order_by(File.path)
    )
    return list(rows.all())


async def known_files(session: AsyncSession, key: str) -> dict[str, str]:
    """Hash -> path of all indexed files of the module, downloads included."""
    rows = await session.execute(
        select(File.sha256, File.path)
        .join(Module, Module.id == File.module_id)
        .where(Module.key == key)
    )
    return {digest: path for digest, path in rows.all()}


async def log_upload(session: AsyncSession, key: str, paths: list[str]) -> None:
    session.add(
        Event(
            source=Source.WEB,
            action="files_uploaded",
            entity="module",
            entity_id=key,
            data={"paths": paths},
        )
    )
    await session.commit()


async def delete_upload(session: AsyncSession, data_dir: Path, file: File, key: str) -> None:
    """Delete an upload from disk and from the index (pages go with it); commit."""
    if not file.path.startswith(path_prefix(key)):
        raise UploadError("only uploaded files can be deleted")
    with contextlib.suppress(FileNotFoundError):
        # the path itself, not what a symlink points to
        (data_dir / file.path).unlink()
    session.add(
        Event(
            source=Source.WEB,
            action="file_deleted",
            entity="file",
            entity_id=str(file.id),
            data={"path": file.path},
        )
    )
    await session.delete(file)
    await session.commit()
