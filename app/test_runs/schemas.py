import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.core.constants import CaseOutcome, RunStatus, Step


class RunTestsIn(BaseModel):
    """POST /submissions/{id}/test-runs: the code project question whose tests to run."""

    question_id: uuid.UUID


class CaseResultOut(BaseModel):
    name: str
    outcome: CaseOutcome
    message: str | None


class TestRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    __test__ = False

    id: uuid.UUID
    submission_id: uuid.UUID
    question_id: uuid.UUID
    step: Step
    status: RunStatus
    passed: int
    failed: int
    skipped: int
    tests: list[CaseResultOut]
    output: str
    duration_ms: int
    created_at: datetime
