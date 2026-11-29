"""Run a code project's tests: the professor's switch and a record of every run.

assignments.test_runs_enabled: whether students can run tests on this assignment.
test_runs: each run's results, for the student, the professor's trail and the tutor.

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ENUM_LENGTH = 32


def upgrade() -> None:
    op.add_column(
        "assignments",
        sa.Column("test_runs_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_table(
        "test_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "submission_id",
            sa.Uuid(),
            sa.ForeignKey("submissions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "question_id",
            sa.Uuid(),
            sa.ForeignKey("questions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("step", sa.String(ENUM_LENGTH), nullable=False),
        sa.Column("status", sa.String(ENUM_LENGTH), nullable=False),
        sa.Column("passed", sa.Integer(), nullable=False),
        sa.Column("failed", sa.Integer(), nullable=False),
        sa.Column("skipped", sa.Integer(), nullable=False),
        sa.Column("tests", sa.JSON(), nullable=False),
        sa.Column("output", sa.Text(), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_test_runs_submission_id", "test_runs", ["submission_id"])
    op.create_index("ix_test_runs_question_id", "test_runs", ["question_id"])
    # Same as 0001: block Supabase's REST API from the table.
    op.execute("ALTER TABLE test_runs ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.drop_table("test_runs")
    op.drop_column("assignments", "test_runs_enabled")
