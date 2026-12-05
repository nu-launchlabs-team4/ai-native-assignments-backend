"""Course materials: a professor's lecture PDF, turned into topics students read and ask about."""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.assignments.models import enum_column
from app.core.constants import MaterialStatus
from app.core.database import Base


class CourseMaterial(Base):
    """One uploaded PDF and the topics made from it. Students see it once it's published."""

    __tablename__ = "course_materials"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("courses.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str] = mapped_column(String(200))
    # Where the PDF is kept (storage.upload_pdf's bucket), so it can be read again or opened.
    source_pdf: Mapped[str] = mapped_column(String(500))
    status: Mapped[MaterialStatus] = mapped_column(
        enum_column(MaterialStatus), default=MaterialStatus.PROCESSING
    )
    # Why processing failed, in words the professor can act on.
    error: Mapped[str | None] = mapped_column(Text)
    pages_total: Mapped[int] = mapped_column(Integer, default=0)
    pages_done: Mapped[int] = mapped_column(Integer, default=0)
    # When the current processing run began, so a run cut off by a restart can be retried.
    processing_started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), server_default=func.now()
    )
    # Null while it's a draft the professor is still reviewing.
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), server_default=func.now()
    )

    topics: Mapped[list["MaterialTopic"]] = relationship(
        back_populates="material",
        cascade="all, delete-orphan",
        order_by="MaterialTopic.position",
        lazy="selectin",
    )


class MaterialTopic(Base):
    """One topic: its text as Markdown, the pages it came from and a few practice questions."""

    __tablename__ = "material_topics"
    __table_args__ = (UniqueConstraint("material_id", "position"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    material_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("course_materials.id", ondelete="CASCADE"), index=True
    )
    # 1-based order in the material.
    position: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(200))
    content: Mapped[str] = mapped_column(Text)
    page_start: Mapped[int | None] = mapped_column(Integer)
    page_end: Mapped[int | None] = mapped_column(Integer)
    # [{"question": ..., "answer": ...}]: answerable from this topic's pages alone.
    practice: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)

    material: Mapped[CourseMaterial] = relationship(back_populates="topics")


class MaterialChatMessage(Base):
    """One message between a student and the tutor about a material. Only that student sees it."""

    __tablename__ = "material_chat_messages"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    material_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("course_materials.id", ondelete="CASCADE"), index=True
    )
    student_id: Mapped[uuid.UUID] = mapped_column(index=True)
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text)
    # The passage the student selected and asked about, if any.
    quote: Mapped[str | None] = mapped_column(Text)
    topic_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("material_topics.id", ondelete="SET NULL")
    )
    # Stamped by the app to the microsecond, so a message and its reply always sort in order.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), server_default=func.now()
    )
