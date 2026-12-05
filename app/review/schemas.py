"""What the professor reads when reviewing submissions: the list, the summary and the trail.

The shapes match the frontend's src/features/submissions-review/types.ts.
"""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from app.core.constants import (
    AnswerType,
    EvaluationVerdict,
    ReviewPriority,
    Step,
    SubmissionStatus,
    SuggestionJudgment,
    TrailEntryKind,
)


class SubmissionListItem(BaseModel):
    id: uuid.UUID
    student_name: str
    status: SubmissionStatus
    submitted_at: datetime | None
    # Null until the reasoning summary is written after the student submits.
    review_priority: ReviewPriority | None


class AssignmentSubmissionsOut(BaseModel):
    assignment_id: uuid.UUID
    assignment_title: str
    submissions: list[SubmissionListItem]


class AISuggestion(BaseModel):
    text: str
    judgment: SuggestionJudgment


class ConceptSuggestions(BaseModel):
    concept: str
    suggestions: list[AISuggestion]


class ReasoningSummary(BaseModel):
    """The one-screen summary from the design doc. Never a cheating score: a review priority,
    always with specific reasons."""

    initial_approach: str
    # The student's own rating before the AI unlocked, 1 to 5.
    confidence: int = Field(ge=1, le=5)
    main_misconception: str | None
    ai_suggestions: list[ConceptSuggestions]
    revision_change: str
    test_cases: list[str]
    interview_synthesis: str
    ai_declaration: str
    review_priority: ReviewPriority
    priority_reasons: list[str] = Field(min_length=1)


class SubmissionReviewOut(BaseModel):
    id: uuid.UUID
    assignment_id: uuid.UUID
    assignment_title: str
    student_name: str
    status: SubmissionStatus
    submitted_at: datetime | None
    summary: ReasoningSummary | None


class TrailAnswer(BaseModel):
    question_number: int
    answer_type: AnswerType
    # The answer as saved: code as written, written answers as text, math as LaTeX lines,
    # and JSON for links, files, graphs and code projects.
    content: str


class RevisedAnswer(BaseModel):
    question_number: int
    answer_type: AnswerType
    before: str
    after: str
    # Why the student changed it, in their words. None when it didn't change.
    reason: str | None = None


class EntryBase(BaseModel):
    id: str
    created_at: datetime


class AttemptEntry(EntryBase):
    kind: Literal[TrailEntryKind.ATTEMPT] = TrailEntryKind.ATTEMPT
    confidence: int
    approach_note: str
    answers: list[TrailAnswer]


class ChatEntry(EntryBase):
    kind: Literal[TrailEntryKind.CHAT] = TrailEntryKind.CHAT
    step: Step
    role: Literal["student", "assistant"]
    content: str


class EvaluationEntry(EntryBase):
    kind: Literal[TrailEntryKind.EVALUATION] = TrailEntryKind.EVALUATION
    verdict: EvaluationVerdict
    test_case: str
    # The evaluate step asks for a verdict and a test case only, so this is empty for now.
    reasoning: str = ""


class RevisionEntry(EntryBase):
    kind: Literal[TrailEntryKind.REVISION] = TrailEntryKind.REVISION
    answers: list[RevisedAnswer]


class InterviewEntry(EntryBase):
    kind: Literal[TrailEntryKind.INTERVIEW] = TrailEntryKind.INTERVIEW
    question: str
    answer: str


class DeclarationEntry(EntryBase):
    kind: Literal[TrailEntryKind.DECLARATION] = TrailEntryKind.DECLARATION
    text: str


TrailEntry = Annotated[
    AttemptEntry | ChatEntry | EvaluationEntry | RevisionEntry | InterviewEntry | DeclarationEntry,
    Field(discriminator="kind"),
]


class SubmissionTrailOut(BaseModel):
    submission_id: uuid.UUID
    assignment_title: str
    student_name: str
    # Everything the student did, oldest first.
    entries: list[TrailEntry]
