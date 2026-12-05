"""SQLAlchemy models for assignments.

Course, Assignment and Question. An assignment holds the AI settings
(ai_policy, help_level, final_check) and an ordered list of questions.
"""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.assignments.join_codes import JOIN_CODE_LENGTH
from app.core.constants import AIPolicy, AnswerType, FinalCheck, HelpLevel
from app.core.database import Base

ENUM_LENGTH = 32


def enum_column(enum_class: type[StrEnum]) -> Enum:
    """Store an enum as its value in a plain VARCHAR column.

    Not a native Postgres enum, so adding a new value later needs no ALTER TYPE.
    """
    return Enum(
        enum_class,
        native_enum=False,
        length=ENUM_LENGTH,
        values_callable=lambda members: [member.value for member in members],
    )


class Course(Base):
    __tablename__ = "courses"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(String(200))
    # The Supabase Auth user id (the JWT "sub"), the same id get_current_user returns.
    professor_id: Mapped[uuid.UUID] = mapped_column(index=True)
    # What the professor shares so students can join (see join_codes.py). Only they see it.
    join_code: Mapped[str] = mapped_column(String(JOIN_CODE_LENGTH), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    assignments: Mapped[list["Assignment"]] = relationship(
        back_populates="course", cascade="all, delete-orphan"
    )


class Enrollment(Base):
    """A student in a course. Students see the course's published assignments."""

    __tablename__ = "enrollments"
    __table_args__ = (UniqueConstraint("course_id", "student_id"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("courses.id", ondelete="CASCADE"), index=True
    )
    # The Supabase Auth user id, like submissions.student_id.
    student_id: Mapped[uuid.UUID] = mapped_column(index=True)
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    course: Mapped[Course] = relationship()


class Assignment(Base):
    __tablename__ = "assignments"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("courses.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str] = mapped_column(String(200))
    instructions: Mapped[str] = mapped_column(Text, default="")
    # Storage path of the uploaded PDF. Set by the PDF upload feature.
    source_pdf: Mapped[str | None] = mapped_column(String(500))
    ai_policy: Mapped[AIPolicy] = mapped_column(enum_column(AIPolicy))
    help_level: Mapped[HelpLevel] = mapped_column(enum_column(HelpLevel))
    final_check: Mapped[FinalCheck] = mapped_column(enum_column(FinalCheck))
    # Whether students see each rubric criterion's points, or only the criteria.
    rubric_points_visible: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    # When it's due, and what it's worth: shown to students up front. Both optional.
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    points: Mapped[int | None] = mapped_column(Integer)
    # Whether students can run their code projects' tests in a sandbox (app/test_runs).
    test_runs_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # Whether students can ask the tutor about the questions during the attempt. It sees only
    # the questions then, never their work. Off whenever the AI policy is prohibited.
    question_help: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    # Whether students tell the tutor's feedback what they make of it (agree or not, and what
    # they'll change) before revising. Off: they go from the feedback straight to revising.
    evaluate_step: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    # An earlier assignment in the same course that this one builds on. Starting this one
    # copies the student's submitted answers to it into the matching questions.
    previous_assignment_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("assignments.id", ondelete="SET NULL")
    )
    # Null while the assignment is a draft that students can't see.
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    course: Mapped[Course] = relationship(back_populates="assignments")
    previous_assignment: Mapped["Assignment | None"] = relationship(remote_side="Assignment.id")
    questions: Mapped[list["Question"]] = relationship(
        back_populates="assignment",
        cascade="all, delete-orphan",
        order_by="Question.position",
        lazy="selectin",
    )


class Question(Base):
    __tablename__ = "questions"
    __table_args__ = (UniqueConstraint("assignment_id", "position"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    assignment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("assignments.id", ondelete="CASCADE"), index=True
    )
    # 1-based order within the assignment.
    position: Mapped[int]
    prompt: Mapped[str] = mapped_column(Text)
    answer_type: Mapped[AnswerType] = mapped_column(enum_column(AnswerType))
    # Only code questions have a language (a Monaco language id such as "python").
    language: Mapped[str | None] = mapped_column(String(32))
    starter_code: Mapped[str | None] = mapped_column(Text)
    # Settings that depend on the answer type, such as the labels a link question asks for:
    # {"link_labels": ["Deployed app", "Source repository"]}. Null for the other types.
    answer_options: Mapped[dict[str, object] | None] = mapped_column(JSON)
    # How the professor grades it: [{"title", "description", "points"}], in order. Optional.
    rubric: Mapped[list[dict[str, object]] | None] = mapped_column(JSON)

    assignment: Mapped[Assignment] = relationship(back_populates="questions")

    @property
    def starter_files(self) -> list[dict[str, object]] | None:
        """The files a code project question starts with. None for other answer types."""
        files = (self.answer_options or {}).get("starter_files")
        return [dict(file) for file in files] if isinstance(files, list) else None

    @property
    def link_labels(self) -> list[str] | None:
        """The links a link question asks for, in order. None for other answer types."""
        labels = (self.answer_options or {}).get("link_labels")
        return [str(label) for label in labels] if isinstance(labels, list) else None
