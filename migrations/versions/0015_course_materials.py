"""Course materials: lecture PDFs turned into topics, and students' questions about them.

course_materials: one uploaded PDF, its processing status and progress, and whether it's published.
material_topics: the topics made from it, with their page range and practice questions.
material_chat_messages: each student's private conversation with the tutor about a material.

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ENUM_LENGTH = 32


def upgrade() -> None:
    op.create_table(
        "course_materials",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "course_id", sa.Uuid(), sa.ForeignKey("courses.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("source_pdf", sa.String(500), nullable=False),
        sa.Column("status", sa.String(ENUM_LENGTH), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("pages_total", sa.Integer(), nullable=False),
        sa.Column("pages_done", sa.Integer(), nullable=False),
        sa.Column(
            "processing_started_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_course_materials_course_id", "course_materials", ["course_id"])
    op.create_table(
        "material_topics",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "material_id",
            sa.Uuid(),
            sa.ForeignKey("course_materials.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("page_start", sa.Integer(), nullable=True),
        sa.Column("page_end", sa.Integer(), nullable=True),
        sa.Column("practice", sa.JSON(), nullable=False),
        sa.UniqueConstraint("material_id", "position"),
    )
    op.create_index("ix_material_topics_material_id", "material_topics", ["material_id"])
    op.create_table(
        "material_chat_messages",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "material_id",
            sa.Uuid(),
            sa.ForeignKey("course_materials.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("student_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("quote", sa.Text(), nullable=True),
        sa.Column(
            "topic_id",
            sa.Uuid(),
            sa.ForeignKey("material_topics.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index(
        "ix_material_chat_messages_material_id", "material_chat_messages", ["material_id"]
    )
    op.create_index(
        "ix_material_chat_messages_student_id", "material_chat_messages", ["student_id"]
    )
    # Same as 0001: block Supabase's REST API from the tables.
    for table in ("course_materials", "material_topics", "material_chat_messages"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.drop_table("material_chat_messages")
    op.drop_table("material_topics")
    op.drop_table("course_materials")
