"""Where documents are on disk. Paths in the database are relative to the data directory."""

from pathlib import Path


def stored_path(data_dir: Path, path: str) -> Path | None:
    """The file `path` (`files.path`) names, or None if it is missing or, e.g. through a
    symlink, outside the data directory."""
    root = data_dir.resolve()
    found = (root / path).resolve()
    return found if found.is_relative_to(root) and found.is_file() else None
