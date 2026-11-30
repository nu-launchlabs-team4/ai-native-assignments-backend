"""Give assignments an optional due date and points, shown to students up front.

Revision ID: 0012
Revises: 0011
Create Date: 2026-11-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Both nullable, so nothing is backfilled; the table already has RLS on.
    op.add_column("assignments", sa.Column("due_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("assignments", sa.Column("points", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("assignments", "points")
    op.drop_column("assignments", "due_at")
