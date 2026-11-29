"""SQLAlchemy models for test runs.

A TestRun is one run of a student's tests on one code project question: which tests
passed and failed, and what the compiler and test runner printed. It gives the student
and the professor context, and the tutor something to ask about. It is never a score.
"""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.assignments.models import enum_column
from app.core.constants import RunStatus, Step
from app.core.database import Base


class TestRun(Base):
    __tablename__ = "test_runs"
    # Not a pytest test class, although tests import it.
    __test__ = False

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    submission_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("submissions.id", ondelete="CASCADE"), index=True
    )
    question_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("questions.id", ondelete="CASCADE"), index=True
    )
    # The step the student was in, so the trail shows runs during the attempt and revision.
    step: Mapped[Step] = mapped_column(enum_column(Step))
    status: Mapped[RunStatus] = mapped_column(enum_column(RunStatus))
    passed: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    skipped: Mapped[int] = mapped_column(Integer, default=0)
    # Every test in order: [{"name", "outcome", "message"}].
    tests: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    # What the compiler and the test runner printed, cut to MAX_TEST_OUTPUT_CHARS.
    output: Mapped[str] = mapped_column(Text, default="")
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    # Stamped here, not by the database clock, so runs a second apart keep their order.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), server_default=func.now()
    )
