"""Keep each submission's generated follow-up questions, so they stay the same on reload.

Revision ID: 0011
Revises: 0010
Create Date: 2026-11-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Nullable: null until the student reaches step 5. The table already has RLS on.
    op.add_column("submissions", sa.Column("interview_questions", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("submissions", "interview_questions")
