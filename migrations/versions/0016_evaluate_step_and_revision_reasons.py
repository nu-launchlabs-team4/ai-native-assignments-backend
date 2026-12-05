"""Let professors turn the evaluate step off, and keep why students changed each answer.

assignments.evaluate_step: on for every assignment, existing ones too, so nothing changes until
a professor turns it off.
submissions.revision_reasons: why the student changed each answer, by question id.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "assignments",
        sa.Column("evaluate_step", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.add_column("submissions", sa.Column("revision_reasons", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("submissions", "revision_reasons")
    op.drop_column("assignments", "evaluate_step")
