"""drop the past-exam index (#74)

The index found tasks by headings in the exam text; Claude finds and reads past exams
through search and file lists instead.

Revision ID: 8d2f61a0c3e7
Revises: 4791aa7acdf9
Create Date: 2026-12-05 19:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "8d2f61a0c3e7"
down_revision: str | None = "4791aa7acdf9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_index(op.f("ix_exam_task_links_task_id"), table_name="exam_task_links")
    op.drop_index(op.f("ix_exam_task_links_file_id"), table_name="exam_task_links")
    op.drop_table("exam_task_links")
    op.drop_index(op.f("ix_exam_tasks_module_id"), table_name="exam_tasks")
    op.drop_index(op.f("ix_exam_tasks_file_id"), table_name="exam_tasks")
    op.drop_table("exam_tasks")


def downgrade() -> None:
    op.create_table(
        "exam_tasks",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("file_id", sa.Integer(), nullable=False),
        sa.Column("module_id", sa.Integer(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("first_page", sa.Integer(), nullable=False),
        sa.Column("last_page", sa.Integer(), nullable=False),
        sa.Column("solution_file_id", sa.Integer(), nullable=True),
        sa.Column("solution_first_page", sa.Integer(), nullable=True),
        sa.Column("solution_last_page", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["file_id"], ["files.id"], name=op.f("fk_exam_tasks_file_id_files"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["module_id"],
            ["modules.id"],
            name=op.f("fk_exam_tasks_module_id_modules"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["solution_file_id"],
            ["files.id"],
            name=op.f("fk_exam_tasks_solution_file_id_files"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_exam_tasks")),
    )
    op.create_index(op.f("ix_exam_tasks_file_id"), "exam_tasks", ["file_id"], unique=False)
    op.create_index(op.f("ix_exam_tasks_module_id"), "exam_tasks", ["module_id"], unique=False)
    op.create_table(
        "exam_task_links",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("task_id", sa.BigInteger(), nullable=False),
        sa.Column("file_id", sa.Integer(), nullable=False),
        sa.Column("page", sa.Integer(), nullable=False),
        sa.Column("score", sa.Double(), nullable=False),
        sa.Column("rank", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["file_id"],
            ["files.id"],
            name=op.f("fk_exam_task_links_file_id_files"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["exam_tasks.id"],
            name=op.f("fk_exam_task_links_task_id_exam_tasks"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_exam_task_links")),
    )
    op.create_index(
        op.f("ix_exam_task_links_file_id"), "exam_task_links", ["file_id"], unique=False
    )
    op.create_index(
        op.f("ix_exam_task_links_task_id"), "exam_task_links", ["task_id"], unique=False
    )
