"""Keep where each tutor reply points in the student's code, for the editor's highlights.

Revision ID: 0013
Revises: 0012
Create Date: 2026-11-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Nullable: null for student messages and replies that point nowhere. RLS is already on.
    op.add_column("chat_messages", sa.Column("locations", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("chat_messages", "locations")
