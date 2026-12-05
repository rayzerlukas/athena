"""modules only, managed in the database (#72)

athena no longer knows semesters: a module is a key, a name and its ILIAS course refs,
managed with `athena modules`. Files live in `<data_dir>/<module>/…`.

- delete lectures, tutorials and exams (only exercise sheets remain),
- keep one module per key: the one of the latest semester; files of the others are
  deleted (with their pages and outline),
- drop the semester from file paths (`ws25/os/VL01.pdf` → `os/VL01.pdf`); the files on
  disk move there with the next crawl (or by hand),
- `modules.ilias_refs` (all course refs, from the semester file) replaces `ilias_ref`;
  drop `semester_id`, `ects` and `config`, and the `semesters` table,
- drop the schedule and personal-state columns of `items` except `submitted`.

The downgrade restores the schema without the modules and items (no installation
depends on it).

Revision ID: 3f1c9a7b2d40
Revises: b7d3a91e4c25
Create Date: 2026-12-05 23:30:00
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "3f1c9a7b2d40"
down_revision: str | None = "b7d3a91e4c25"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")
ITEM_COLUMNS = ("starts_at", "ends_at", "room", "cancelled", "attended", "presented")
ITEM_COLUMNS += ("points", "max_points", "grade", "notes")


def _refs(ilias_ref: int | None, config: dict[str, Any] | None) -> list[int]:
    """All course refs of a module: `ilias_ref` of its semester-file definition
    (an int, or a list of ints and `{ref: …, folder: …}`), else the stored first ref."""
    raw = (config or {}).get("ilias_ref")
    if isinstance(raw, int):
        return [raw]
    if isinstance(raw, list):
        refs = [r if isinstance(r, int) else r.get("ref") for r in raw]
        return [int(r) for r in refs if r is not None]
    return [ilias_ref] if ilias_ref is not None else []


def upgrade() -> None:
    op.execute("DELETE FROM items WHERE kind IN ('lecture', 'tutorial', 'exam')")
    op.execute(
        """
        DELETE FROM modules m USING semesters s, modules newer, semesters ns
        WHERE s.id = m.semester_id AND newer.key = m.key AND ns.id = newer.semester_id
          AND (ns.start_date, ns.id) > (s.start_date, s.id)
        """
    )
    op.execute("DELETE FROM files WHERE module_id IS NULL")
    op.execute(r"UPDATE files SET path = regexp_replace(path, '^[^/]+/', '')")

    op.add_column(
        "modules",
        sa.Column(
            "ilias_refs",
            postgresql.ARRAY(sa.BigInteger()),
            server_default="{}",
            nullable=False,
        ),
    )
    conn = op.get_bind()
    modules = sa.table(
        "modules",
        sa.column("id", sa.Integer()),
        sa.column("ilias_ref", sa.BigInteger()),
        sa.column("config", JSON),
        sa.column("ilias_refs", postgresql.ARRAY(sa.BigInteger())),
    )
    for module_id, ilias_ref, config in conn.execute(
        sa.select(modules.c.id, modules.c.ilias_ref, modules.c.config)
    ).all():
        conn.execute(
            modules.update()
            .where(modules.c.id == module_id)
            .values(ilias_refs=_refs(ilias_ref, config))
        )

    op.drop_constraint(op.f("uq_modules_semester_id"), "modules", type_="unique")
    op.drop_constraint(op.f("fk_modules_semester_id_semesters"), "modules", type_="foreignkey")
    for column in ("semester_id", "ects", "ilias_ref", "config"):
        op.drop_column("modules", column)
    op.create_unique_constraint(op.f("uq_modules_key"), "modules", ["key"])
    op.drop_table("semesters")
    for column in ITEM_COLUMNS:
        op.drop_column("items", column)


def downgrade() -> None:
    op.execute("DELETE FROM items")
    op.execute("DELETE FROM modules")
    op.add_column("items", sa.Column("starts_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("items", sa.Column("ends_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("items", sa.Column("room", sa.String(length=100), nullable=True))
    op.add_column("items", sa.Column("cancelled", sa.Boolean(), nullable=False))
    op.add_column("items", sa.Column("attended", sa.Boolean(), nullable=True))
    op.add_column("items", sa.Column("presented", sa.Boolean(), nullable=True))
    op.add_column("items", sa.Column("points", sa.Numeric(precision=6, scale=2), nullable=True))
    op.add_column("items", sa.Column("max_points", sa.Numeric(precision=6, scale=2), nullable=True))
    op.add_column("items", sa.Column("grade", sa.Numeric(precision=3, scale=1), nullable=True))
    op.add_column("items", sa.Column("notes", sa.Text(), nullable=True))

    op.create_table(
        "semesters",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("label", sa.String(length=64), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_semesters")),
    )
    op.drop_constraint(op.f("uq_modules_key"), "modules", type_="unique")
    op.drop_column("modules", "ilias_refs")
    op.add_column("modules", sa.Column("semester_id", sa.String(length=32), nullable=False))
    op.add_column("modules", sa.Column("ects", sa.Numeric(precision=4, scale=1), nullable=True))
    op.add_column("modules", sa.Column("ilias_ref", sa.BigInteger(), nullable=True))
    op.add_column("modules", sa.Column("config", JSON, nullable=False))
    op.create_foreign_key(
        op.f("fk_modules_semester_id_semesters"),
        "modules",
        "semesters",
        ["semester_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_unique_constraint(op.f("uq_modules_semester_id"), "modules", ["semester_id", "key"])
