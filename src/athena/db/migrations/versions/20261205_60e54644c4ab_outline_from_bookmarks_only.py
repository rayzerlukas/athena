"""outline from PDF bookmarks only (#75)

Outlines used to be guessed from slide titles and Markdown/LaTeX headings when a document
had no PDF bookmarks. `outline_entries` does not record where an entry came from, so the
guessed entries cannot be told apart from bookmark entries. Instead:

- delete all outline entries, so no guessed chapter is served from now on,
- mark the PDFs that had entries for re-extraction; the next crawl rebuilds their outline
  from bookmarks (text files never have bookmarks and need nothing).

A marked PDF that is missing on disk shows an extraction error after the next crawl
(`files.extraction_error`; read_document and outline say so).

Revision ID: 60e54644c4ab
Revises: 8d2f61a0c3e7
Create Date: 2026-12-05 21:00:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "60e54644c4ab"
down_revision: str | None = "8d2f61a0c3e7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "UPDATE files SET text_sha256 = NULL "
        "WHERE lower(path) LIKE '%.pdf' "
        "AND id IN (SELECT DISTINCT file_id FROM outline_entries)"
    )
    op.execute("DELETE FROM outline_entries")


def downgrade() -> None:
    # The older code guesses outlines for documents without bookmarks; re-extract all
    # documents so it can rebuild them.
    op.execute("UPDATE files SET text_sha256 = NULL")
