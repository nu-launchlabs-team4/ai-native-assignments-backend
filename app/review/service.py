"""Business logic for the professor's review. Routes call these functions and stay thin.

Everything here only reads. A professor sees submissions to their own courses' assignments,
and anything else is a 404, so ids can't be probed.
"""

import logging
import uuid
from datetime import UTC, datetime

from fastapi import HTTPException, status
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai import summary as summaries
from app.ai.llm import AIUnavailableError
from app.ai.models import ChatMessage
from app.ai.service import asked_before_attempt
from app.assignments.models import Assignment, Course, Question
from app.core.constants import Step, SubmissionStatus, TrailEntryKind
from app.core.security import CurrentUser
from app.review.schemas import (
    AssignmentSubmissionsOut,
    AttemptEntry,
    ChatEntry,
    DeclarationEntry,
    EvaluationEntry,
    InterviewEntry,
    ReasoningSummary,
    RevisedAnswer,
    RevisionEntry,
    SubmissionListItem,
    SubmissionReviewOut,
    SubmissionTrailOut,
    TrailAnswer,
    TrailEntry,
)
from app.submissions.models import Submission
from app.users.models import User

logger = logging.getLogger(__name__)

ASSIGNMENT_NOT_FOUND = "Assignment not found"
SUBMISSION_NOT_FOUND = "Submission not found"
NOT_SUBMITTED = "The summary is written after the student submits"
UNKNOWN_STUDENT = "Student"
# When entries share a moment (the interview and the declaration are saved together), they
# keep the order of the five steps.
KIND_ORDER = {kind: index for index, kind in enumerate(TrailEntryKind)}


def list_submissions(
    db: Session, professor: CurrentUser, assignment_id: uuid.UUID
) -> AssignmentSubmissionsOut:
    """Every student's submission to one of the professor's assignments: submitted first,
    newest first, then work in progress."""
    assignment = db.scalar(
        select(Assignment)
        .join(Course, Course.id == Assignment.course_id)
        .where(Assignment.id == assignment_id, Course.professor_id == _user_uuid(professor))
    )
    if assignment is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ASSIGNMENT_NOT_FOUND)
    rows = db.execute(
        select(Submission, User.email)
        .outerjoin(User, User.id == Submission.student_id)
        .where(Submission.assignment_id == assignment.id)
    ).all()
    rows = sorted(
        rows,
        key=lambda row: (
            row[0].submitted_at is None,
            -_aware(row[0].submitted_at).timestamp() if row[0].submitted_at else 0,
            row[1] or "",
        ),
    )
    return AssignmentSubmissionsOut(
        assignment_id=assignment.id,
        assignment_title=assignment.title,
        submissions=[
            SubmissionListItem(
                id=submission.id,
                student_name=email or UNKNOWN_STUDENT,
                status=submission.status,
                submitted_at=submission.submitted_at,
                review_priority=summary.review_priority
                if (summary := read_summary(submission))
                else None,
            )
            for submission, email in rows
        ],
    )


def get_review(
    db: Session, professor: CurrentUser, submission_id: uuid.UUID
) -> SubmissionReviewOut:
    """One submission for its professor, with the reasoning summary once it's written."""
    submission, student_name = _get_for_professor(db, professor, submission_id)
    return SubmissionReviewOut(
        id=submission.id,
        assignment_id=submission.assignment_id,
        assignment_title=submission.assignment.title,
        student_name=student_name,
        status=submission.status,
        submitted_at=submission.submitted_at,
        summary=read_summary(submission),
    )


def write_summary(
    db: Session, professor: CurrentUser, submission_id: uuid.UUID
) -> SubmissionReviewOut:
    """Write the submission's reasoning summary again, such as when the model was down."""
    submission, _ = _get_for_professor(db, professor, submission_id)
    if submission.status != SubmissionStatus.SUBMITTED:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=NOT_SUBMITTED)
    try:
        summaries.write_summary(db, submission)
    except AIUnavailableError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    return get_review(db, professor, submission_id)


def get_trail(db: Session, professor: CurrentUser, submission_id: uuid.UUID) -> SubmissionTrailOut:
    """Everything the student did, oldest first: the attempt, the tutor conversation, the
    evaluation, the revision, the interview and the AI declaration."""
    submission, student_name = _get_for_professor(db, professor, submission_id)
    messages = db.scalars(
        select(ChatMessage)
        .where(ChatMessage.submission_id == submission.id)
        .order_by(ChatMessage.created_at, ChatMessage.id)
    ).all()
    entries = _trail_entries(submission, messages)
    entries.sort(key=lambda entry: (_aware(entry.created_at), KIND_ORDER[entry.kind]))
    return SubmissionTrailOut(
        submission_id=submission.id,
        assignment_title=submission.assignment.title,
        student_name=student_name,
        entries=entries,
    )


def _trail_entries(submission: Submission, messages: list[ChatMessage]) -> list[TrailEntry]:
    questions = sorted(submission.assignment.questions, key=lambda q: q.position)
    revision = [entry for entry in submission.entries if entry.step == Step.REVISE]
    # Saving the evaluation starts the revision, so the revision's first answers are stamped
    # with the evaluation's time. Chat before it was about the feedback; after it, the revision.
    evaluated_at = min((_aware(entry.created_at) for entry in revision), default=None)
    entries: list[TrailEntry] = []
    sid = submission.id

    if submission.attempt_submitted_at is not None:
        entries.append(
            AttemptEntry(
                id=f"{sid}:attempt",
                created_at=submission.attempt_submitted_at,
                confidence=submission.confidence or 1,
                approach_note=submission.approach_note or "",
                answers=_answers(questions, submission.attempt_answers),
            )
        )
    for message in messages:
        sent = _aware(message.created_at)
        entries.append(
            ChatEntry(
                id=str(message.id),
                created_at=sent,
                step=_chat_step(submission, sent, evaluated_at),
                role="assistant" if message.role == "assistant" else "student",
                content=message.content,
            )
        )
    if submission.evaluation_verdict is not None:
        entries.append(
            EvaluationEntry(
                id=f"{sid}:evaluation",
                created_at=evaluated_at or _aware(submission.updated_at),
                verdict=submission.evaluation_verdict,
                test_case=submission.evaluation_test_case or "",
            )
        )
    if revision:
        before = submission.attempt_answers
        after = submission.revision_answers
        reasons = submission.revision_reasons or {}
        entries.append(
            RevisionEntry(
                id=f"{sid}:revision",
                # The revision's last edit.
                created_at=max(_aware(entry.updated_at) for entry in revision),
                answers=[
                    RevisedAnswer(
                        question_number=q.position,
                        answer_type=q.answer_type,
                        before=before.get(q.id, ""),
                        after=after.get(q.id, ""),
                        reason=reasons.get(str(q.id)),
                    )
                    for q in questions
                ],
            )
        )
    if submission.submitted_at is not None:
        for index, item in enumerate(submission.interview_answers or []):
            entries.append(
                InterviewEntry(
                    id=f"{sid}:interview:{index}",
                    created_at=submission.submitted_at,
                    question=item.get("question", ""),
                    answer=item.get("answer", ""),
                )
            )
        if submission.ai_declaration:
            entries.append(
                DeclarationEntry(
                    id=f"{sid}:declaration",
                    created_at=submission.submitted_at,
                    text=submission.ai_declaration,
                )
            )
    return entries


def _answers(questions: list[Question], answers: dict[uuid.UUID, str]) -> list[TrailAnswer]:
    return [
        TrailAnswer(
            question_number=question.position,
            answer_type=question.answer_type,
            content=answers.get(question.id, ""),
        )
        for question in questions
    ]


def read_summary(submission: Submission) -> ReasoningSummary | None:
    """The reasoning summary saved on the submission (backend #12), or None until then."""
    if not submission.summary:
        return None
    try:
        return ReasoningSummary.model_validate_json(submission.summary)
    except ValidationError:
        logger.warning("Unreadable reasoning summary submission_id=%s", submission.id)
        return None


def _get_for_professor(
    db: Session, professor: CurrentUser, submission_id: uuid.UUID
) -> tuple[Submission, str]:
    row = db.execute(
        select(Submission, User.email)
        .join(Assignment, Assignment.id == Submission.assignment_id)
        .join(Course, Course.id == Assignment.course_id)
        .outerjoin(User, User.id == Submission.student_id)
        .where(Submission.id == submission_id, Course.professor_id == _user_uuid(professor))
    ).first()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=SUBMISSION_NOT_FOUND)
    submission, email = row
    return submission, email or UNKNOWN_STUDENT


def _chat_step(submission: Submission, sent: datetime, evaluated_at: datetime | None) -> Step:
    """The step a tutor message belongs to: before the attempt (questions only), about the
    feedback, or during the revision."""
    if asked_before_attempt(submission, sent):
        return Step.ATTEMPT
    return Step.REVISE if evaluated_at and sent >= evaluated_at else Step.FEEDBACK


def _aware(moment: datetime) -> datetime:
    # SQLite (the tests' database) drops the time zone; Postgres keeps it.
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _user_uuid(user: CurrentUser) -> uuid.UUID:
    return uuid.UUID(user.id)
