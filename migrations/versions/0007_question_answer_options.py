"""Add questions.answer_options, for settings that depend on the answer type.

Link questions keep their labels there: {"link_labels": ["Deployed app", "Source repository"]}.

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Nullable, so existing questions need no backfill; questions already has RLS on.
    op.add_column("questions", sa.Column("answer_options", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("questions", "answer_options")
