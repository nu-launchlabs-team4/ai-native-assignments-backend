"""Pydantic request and response schemas for submissions."""

import uuid
from datetime import datetime
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.assignments.schemas import MAX_QUESTIONS, AssignmentOut, UtcDatetime
from app.core.constants import EvaluationVerdict, Step, SubmissionStatus

# Room for a code project: a package of classes and their tests.
MAX_ANSWER_CHARS = 200_000
MAX_APPROACH_NOTE_CHARS = 1_000
MAX_TEST_CASE_CHARS = 10_000
MAX_REVISION_REASON_CHARS = 1_000
MAX_INTERVIEW_QUESTION_CHARS = 2_000
MAX_INTERVIEW_ANSWER_CHARS = 10_000
MAX_INTERVIEW_ANSWERS = 10
MAX_AI_DECLARATION_CHARS = 5_000

Answer = Annotated[str, Field(max_length=MAX_ANSWER_CHARS)]
# Answers keyed by question id. Code as written, text as plain text,
# math as LaTeX lines separated by "\n".
AnswerMap = Annotated[dict[uuid.UUID, Answer], Field(max_length=MAX_QUESTIONS)]


class SubmissionStart(BaseModel):
    assignment_id: uuid.UUID


class AnswersSave(BaseModel):
    """A draft save. Only the questions sent are changed, so autosave can send just one."""

    answers: AnswerMap


class AttemptFinish(BaseModel):
    confidence: int = Field(ge=1, le=5)
    approach_note: str = Field(min_length=1, max_length=MAX_APPROACH_NOTE_CHARS)


class EvaluationSave(BaseModel):
    verdict: EvaluationVerdict
    test_case: str = Field(min_length=1, max_length=MAX_TEST_CASE_CHARS)


class RevisionFinish(BaseModel):
    """Handing in the revision: why the student changed each answer they changed, by question.
    Unchanged answers need no reason."""

    reasons: dict[uuid.UUID, Annotated[str, Field(max_length=MAX_REVISION_REASON_CHARS)]] = {}


class InterviewAnswer(BaseModel):
    question: str = Field(min_length=1, max_length=MAX_INTERVIEW_QUESTION_CHARS)
    answer: str = Field(min_length=1, max_length=MAX_INTERVIEW_ANSWER_CHARS)


class ExplanationSave(BaseModel):
    interview_answers: list[InterviewAnswer] = Field(min_length=1, max_length=MAX_INTERVIEW_ANSWERS)
    ai_declaration: str = Field(min_length=1, max_length=MAX_AI_DECLARATION_CHARS)


class SubmissionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    assignment_id: uuid.UUID
    status: SubmissionStatus
    current_step: Step
    confidence: int | None
    approach_note: str | None
    attempt_submitted_at: datetime | None
    evaluation_verdict: EvaluationVerdict | None
    evaluation_test_case: str | None
    interview_answers: list[InterviewAnswer] | None
    ai_declaration: str | None
    # Why the student changed each answer they changed, by question id.
    revision_reasons: dict[uuid.UUID, str] | None = None
    submitted_at: datetime | None
    created_at: datetime
    updated_at: datetime
    attempt_answers: dict[uuid.UUID, str]
    revision_answers: dict[uuid.UUID, str]
    # Set when the answers started from the student's work on the previous assignment.
    started_from_submission_id: uuid.UUID | None = None
    # The assignment and its questions, so the workspace needs one request.
    assignment: AssignmentOut

    @model_validator(mode="after")
    def hide_rubric_points(self) -> Self:
        # Only the student sees a SubmissionOut, so points go unless the professor shows them.
        if not self.assignment.rubric_points_visible:
            for question in self.assignment.questions:
                for criterion in question.rubric or []:
                    criterion.points = None
        return self


class StudentAssignmentOut(BaseModel):
    """A published assignment in one of the student's courses, with their progress on it."""

    id: uuid.UUID
    title: str
    course_id: uuid.UUID
    course_title: str
    published_at: datetime
    # When it's due and what it's worth, if the professor set them.
    due_at: UtcDatetime | None
    points: int | None
    # None until the student opens the assignment.
    submission_id: uuid.UUID | None
    status: SubmissionStatus | None
    current_step: Step | None


class UploadedFileOut(BaseModel):
    """A file just stored for a file question. Add it to the answer to keep it."""

    path: str
    name: str
    content_type: str
    size: int


class FileLinkOut(BaseModel):
    """A link that opens a private answer file for a few minutes."""

    url: str
    expires_in: int
