"""Let an assignment build on a previous one, and record where a submission started.

assignments.previous_assignment_id: an earlier assignment in the same course.
submissions.started_from_submission_id: the student's submission to it, copied as the start.

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Both nullable, so nothing is backfilled; both tables already have RLS on.
    op.add_column(
        "assignments",
        sa.Column(
            "previous_assignment_id",
            sa.Uuid(),
            sa.ForeignKey("assignments.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "submissions",
        sa.Column(
            "started_from_submission_id",
            sa.Uuid(),
            sa.ForeignKey("submissions.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("submissions", "started_from_submission_id")
    op.drop_column("assignments", "previous_assignment_id")
