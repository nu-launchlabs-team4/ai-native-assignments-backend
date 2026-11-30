"""The professor's analytics: what needs attention, how each assignment is going, and what the
class shares. Class-level numbers only, except the attention list. Any aggregate behind fewer
than MIN_STUDENTS_FOR_AGGREGATES students is None. No cheating score and no ranking.

The shapes match the frontend's src/features/analytics/types.ts.
"""

import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from app.assignments.schemas import UtcDatetime
from app.core.constants import ReviewPriority

# The attention list


class ReviewAttention(BaseModel):
    kind: Literal["review"] = "review"
    submission_id: uuid.UUID
    student_name: str
    assignment_id: uuid.UUID
    assignment_title: str
    review_priority: Literal[ReviewPriority.WORTH_REVIEWING, ReviewPriority.NEEDS_CONVERSATION]
    reasons: list[str]


class DueSoonAttention(BaseModel):
    kind: Literal["due_soon"] = "due_soon"
    assignment_id: uuid.UUID
    assignment_title: str
    course_title: str
    due_at: UtcDatetime
    enrolled: int
    not_started: int


class DraftAttention(BaseModel):
    kind: Literal["draft"] = "draft"
    assignment_id: uuid.UUID
    assignment_title: str
    course_title: str


class SummaryFailedAttention(BaseModel):
    kind: Literal["summary_failed"] = "summary_failed"
    submission_id: uuid.UUID
    student_name: str
    assignment_id: uuid.UUID
    assignment_title: str


AttentionItem = Annotated[
    ReviewAttention | DueSoonAttention | DraftAttention | SummaryFailedAttention,
    Field(discriminator="kind"),
]


class AttentionOut(BaseModel):
    # Most urgent first.
    items: list[AttentionItem]


# The assignment overview


class ProgressFunnel(BaseModel):
    enrolled: int
    started: int
    attempt_done: int
    revised: int
    submitted: int


class StepCounts(BaseModel):
    attempt: int
    feedback: int
    evaluate: int
    revise: int
    explain: int


class StepSeconds(BaseModel):
    attempt: float
    feedback: float
    evaluate: float
    revise: float
    explain: float


class PriorityCounts(BaseModel):
    routine: int
    worth_reviewing: int
    needs_conversation: int


class Timing(BaseModel):
    on_time: int
    late: int


class QuestionOverview(BaseModel):
    question_id: uuid.UUID
    position: int
    # Share of test runs that passed, 0 to 1. None without tests, or too few students.
    test_pass_rate: float | None
    # Share of students whose answer changed in the revision, 0 to 1.
    changed_in_revision: float | None
    # Tutor replies that named this question.
    tutor_mentions: int


class AssignmentOverviewOut(BaseModel):
    assignment_id: uuid.UUID
    title: str
    due_at: UtcDatetime | None
    funnel: ProgressFunnel
    # Students on each step now (not counting those who submitted).
    on_step: StepCounts
    review_priority: PriorityCounts | None
    timing: Timing | None
    questions: list[QuestionOverview]
    median_seconds_per_step: StepSeconds | None


# Class insights


class MisconceptionOut(BaseModel):
    label: str
    count: int
    # The students whose summaries the misconceptions came from.
    of: int
    submission_ids: list[uuid.UUID]


class SuggestionCounts(BaseModel):
    accepted: int
    changed: int
    rejected: int


class VerdictCounts(BaseModel):
    correct: int
    partly_correct: int
    incorrect: int


class MessageBucket(BaseModel):
    label: str
    students: int


class AIUseOut(BaseModel):
    suggestions: SuggestionCounts
    verdicts: VerdictCounts
    messages_per_student: list[MessageBucket]


class ConfidenceRow(BaseModel):
    confidence: int
    priority: PriorityCounts


class ClassInsightsOut(BaseModel):
    scope: Literal["course", "assignment"]
    id: uuid.UUID
    title: str
    # Students with a written summary: the numbers below come from them.
    students: int
    misconceptions: list[MisconceptionOut] | None
    ai_use: AIUseOut | None
    confidence: list[ConfidenceRow] | None
