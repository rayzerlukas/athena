"""sheet deadlines only from ILIAS (#73)

Sheet deadlines used to come from ILIAS, the sheet text (`due_source = 'text'`) or the
semester-file rhythm (`'rhythm'`, which also set the sheet's release as `starts_at`).
Only ILIAS remains:

- reset `due_at` and `due_source` of exercise sheets whose deadline did not come from
  ILIAS; they count as "deadline unknown" until ILIAS gives one,
- reset `starts_at` of exercise sheets: only the rhythm set it (estimated release day).

The downgrade changes nothing: the old values cannot be restored (the next crawl of the
old version would recompute them).

Revision ID: b7d3a91e4c25
Revises: 60e54644c4ab
Create Date: 2026-12-05 23:00:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "b7d3a91e4c25"
down_revision: str | None = "60e54644c4ab"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "UPDATE items SET due_at = NULL, due_source = NULL "
        "WHERE kind = 'exercise_sheet' AND due_source IS DISTINCT FROM 'ilias'"
    )
    op.execute("UPDATE items SET starts_at = NULL WHERE kind = 'exercise_sheet'")


def downgrade() -> None:
    pass
