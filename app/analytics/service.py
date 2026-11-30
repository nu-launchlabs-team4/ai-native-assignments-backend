"""Business logic for the professor's analytics. Everything here only reads.

A professor sees their own courses only; anything else is a 404. Class-level numbers from fewer
than MIN_STUDENTS_FOR_AGGREGATES students come back as None, so no student can be picked out.
"""

import re
import statistics
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.ai.misconceptions import group_misconceptions
from app.ai.models import ChatMessage
from app.analytics.schemas import (
    AIUseOut,
    AssignmentOverviewOut,
    AttentionItem,
    AttentionOut,
    ClassInsightsOut,
    ConfidenceRow,
    DraftAttention,
    DueSoonAttention,
    MessageBucket,
    MisconceptionOut,
    PriorityCounts,
    ProgressFunnel,
    QuestionOverview,
    ReviewAttention,
    StepCounts,
    StepSeconds,
    SuggestionCounts,
    SummaryFailedAttention,
    Timing,
    VerdictCounts,
)
from app.assignments.models import Assignment, Course, Enrollment
from app.core.constants import (
    DUE_SOON_HOURS,
    MIN_STUDENTS_FOR_AGGREGATES,
    SUMMARY_GRACE_MINUTES,
    EvaluationVerdict,
    ReviewPriority,
    RunStatus,
    Step,
    SubmissionStatus,
    SuggestionJudgment,
)
from app.core.security import CurrentUser
from app.review.schemas import ReasoningSummary
from app.review.service import read_summary
from app.sessions.models import WorkSession
from app.sessions.service import seconds_per_step
from app.submissions.models import Submission
from app.test_runs.models import TestRun
from app.users.models import User

ASSIGNMENT_NOT_FOUND = "Assignment not found"
COURSE_NOT_FOUND = "Course not found"
UNKNOWN_STUDENT = "Student"
MAX_REVIEW_ITEMS = 50
# "Question 2", "question 2", "Q 2" and "Q2", as the tutor names them (backend #84).
QUESTION_MENTION = re.compile(r"\b(?:question|q)\s*(\d+)\b", re.IGNORECASE)
# Tutor messages per student, in buckets: (label, fewest, most).
MESSAGE_BUCKETS = (("0", 0, 0), ("1–5", 1, 5), ("6–15", 6, 15), ("16+", 16, None))
STEPS = tuple(Step)


# The attention list


def attention(db: Session, professor: CurrentUser) -> AttentionOut:
    """What needs the professor across their courses, most urgent first: submissions to look
    at, assignments due soon that students haven't started, failed summaries, then drafts."""
    professor_id = uuid.UUID(professor.id)
    now = datetime.now(UTC)
    conversations: list[tuple[datetime, ReviewAttention]] = []
    reviews: list[tuple[datetime, ReviewAttention]] = []
    failed: list[SummaryFailedAttention] = []

    rows = db.execute(
        select(Submission, Assignment, User.email)
        .join(Assignment, Assignment.id == Submission.assignment_id)
        .join(Course, Course.id == Assignment.course_id)
        .outerjoin(User, User.id == Submission.student_id)
        .where(Course.professor_id == professor_id, Submission.status == SubmissionStatus.SUBMITTED)
    ).all()
    for submission, assignment, email in rows:
        submitted_at = _aware(submission.submitted_at) if submission.submitted_at else now
        summary = read_summary(submission)
        if summary is None:
            # The summary is written in the background just after submitting.
            if now - submitted_at > timedelta(minutes=SUMMARY_GRACE_MINUTES):
                failed.append(
                    SummaryFailedAttention(
                        submission_id=submission.id,
                        student_name=email or UNKNOWN_STUDENT,
                        assignment_id=assignment.id,
                        assignment_title=assignment.title,
                    )
                )
            continue
        if summary.review_priority == ReviewPriority.ROUTINE:
            continue
        item = ReviewAttention(
            submission_id=submission.id,
            student_name=email or UNKNOWN_STUDENT,
            assignment_id=assignment.id,
            assignment_title=assignment.title,
            review_priority=summary.review_priority,
            reasons=summary.priority_reasons,
        )
        bucket = (
            conversations
            if summary.review_priority == ReviewPriority.NEEDS_CONVERSATION
            else reviews
        )
        bucket.append((submitted_at, item))

    # Conversations first, then reviews, each newest first.
    items: list[AttentionItem] = [
        item for group in (conversations, reviews) for _, item in sorted(group, key=_newest_first)
    ][:MAX_REVIEW_ITEMS]
    items.extend(_due_soon(db, professor_id, now))
    items.extend(failed)
    items.extend(_drafts(db, professor_id))
    return AttentionOut(items=items)


def _newest_first(entry: tuple[datetime, ReviewAttention]) -> float:
    return -entry[0].timestamp()


def _due_soon(db: Session, professor_id: uuid.UUID, now: datetime) -> list[DueSoonAttention]:
    rows = db.execute(
        select(Assignment, Course.title)
        .join(Course, Course.id == Assignment.course_id)
        .where(
            Course.professor_id == professor_id,
            Assignment.published_at.is_not(None),
            Assignment.due_at.is_not(None),
        )
    ).all()
    items: list[tuple[datetime, DueSoonAttention]] = []
    for assignment, course_title in rows:
        due_at = _aware(assignment.due_at)
        if not now < due_at <= now + timedelta(hours=DUE_SOON_HOURS):
            continue
        enrolled = set(_enrolled(db, assignment.course_id))
        started = set(
            db.scalars(
                select(Submission.student_id).where(Submission.assignment_id == assignment.id)
            )
        )
        not_started = len(enrolled - started)
        if not_started:
            items.append(
                (
                    due_at,
                    DueSoonAttention(
                        assignment_id=assignment.id,
                        assignment_title=assignment.title,
                        course_title=course_title,
                        due_at=due_at,
                        enrolled=len(enrolled),
                        not_started=not_started,
                    ),
                )
            )
    return [item for _, item in sorted(items, key=lambda entry: entry[0])]


def _drafts(db: Session, professor_id: uuid.UUID) -> list[DraftAttention]:
    rows = db.execute(
        select(Assignment, Course.title)
        .join(Course, Course.id == Assignment.course_id)
        .where(Course.professor_id == professor_id, Assignment.published_at.is_(None))
        .order_by(Assignment.created_at.desc(), Assignment.id)
    ).all()
    return [
        DraftAttention(
            assignment_id=assignment.id,
            assignment_title=assignment.title,
            course_title=course_title,
        )
        for assignment, course_title in rows
    ]


# The assignment overview


def overview(
    db: Session, professor: CurrentUser, assignment_id: uuid.UUID
) -> AssignmentOverviewOut:
    """How an assignment is going: how far students got, review priorities, timing, each
    question, and time per step."""
    assignment = _owned_assignment(db, professor, assignment_id)
    submissions = _submissions(db, [assignment.id])
    submitted = [s for s in submissions if s.status == SubmissionStatus.SUBMITTED]
    summaries = [summary for s in submitted if (summary := read_summary(s))]
    in_progress = [s for s in submissions if s.status != SubmissionStatus.SUBMITTED]

    funnel = ProgressFunnel(
        enrolled=len(_enrolled(db, assignment.course_id)),
        started=len(submissions),
        attempt_done=sum(1 for s in submissions if s.attempt_submitted_at is not None),
        revised=sum(1 for s in submissions if _revised(s)),
        submitted=len(submitted),
    )
    on_step = StepCounts(
        **{step.value: sum(1 for s in in_progress if s.current_step == step) for step in STEPS}
    )
    return AssignmentOverviewOut(
        assignment_id=assignment.id,
        title=assignment.title,
        due_at=assignment.due_at,
        funnel=funnel,
        on_step=on_step,
        review_priority=_priority_counts(summaries) if _enough(summaries) else None,
        timing=_timing(assignment, submitted),
        questions=_questions(db, assignment, submissions),
        median_seconds_per_step=_median_time(db, submissions),
    )


def _revised(submission: Submission) -> bool:
    return (
        submission.status == SubmissionStatus.SUBMITTED or submission.current_step == Step.EXPLAIN
    )


def _timing(assignment: Assignment, submitted: list[Submission]) -> Timing | None:
    if assignment.due_at is None or not _enough(submitted):
        return None
    due_at = _aware(assignment.due_at)
    late = sum(1 for s in submitted if s.submitted_at and _aware(s.submitted_at) > due_at)
    return Timing(on_time=len(submitted) - late, late=late)


def _questions(
    db: Session, assignment: Assignment, submissions: list[Submission]
) -> list[QuestionOverview]:
    ids = [s.id for s in submissions]
    runs = db.scalars(select(TestRun).where(TestRun.submission_id.in_(ids))).all() if ids else []
    mentions = _mentions(_tutor_messages(db, ids))
    out: list[QuestionOverview] = []
    for question in sorted(assignment.questions, key=lambda q: q.position):
        question_runs = [run for run in runs if run.question_id == question.id]
        runners = {run.submission_id for run in question_runs}
        passed = sum(1 for run in question_runs if run.status == RunStatus.PASSED)
        revised = [
            s
            for s in submissions
            if question.id in s.revision_answers and question.id in s.attempt_answers
        ]
        changed = sum(
            1 for s in revised if s.revision_answers[question.id] != s.attempt_answers[question.id]
        )
        out.append(
            QuestionOverview(
                question_id=question.id,
                position=question.position,
                test_pass_rate=passed / len(question_runs) if _enough(runners) else None,
                changed_in_revision=changed / len(revised) if _enough(revised) else None,
                tutor_mentions=mentions.get(question.position, 0),
            )
        )
    return out


def _median_time(db: Session, submissions: list[Submission]) -> StepSeconds | None:
    """The median time per step across students, from their work sessions."""
    ids = [s.id for s in submissions]
    if not ids:
        return None
    per_student: dict[uuid.UUID, dict[Step, float]] = {}
    for session in db.scalars(select(WorkSession).where(WorkSession.submission_id.in_(ids))):
        totals = per_student.setdefault(session.submission_id, {})
        for step, seconds in seconds_per_step(session).items():
            totals[step] = totals.get(step, 0.0) + seconds
    if not _enough(per_student):
        return None
    medians = {}
    for step in STEPS:
        times = [totals[step] for totals in per_student.values() if totals.get(step)]
        medians[step.value] = round(statistics.median(times)) if times else 0
    return StepSeconds(**medians)


# Class insights


def course_insights(db: Session, professor: CurrentUser, course_id: uuid.UUID) -> ClassInsightsOut:
    """What a course's students share across its assignments."""
    course = db.scalar(
        select(Course).where(Course.id == course_id, Course.professor_id == uuid.UUID(professor.id))
    )
    if course is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=COURSE_NOT_FOUND)
    assignment_ids = list(
        db.scalars(select(Assignment.id).where(Assignment.course_id == course.id))
    )
    return _insights(db, "course", course.id, course.title, assignment_ids)


def assignment_insights(
    db: Session, professor: CurrentUser, assignment_id: uuid.UUID
) -> ClassInsightsOut:
    """What one assignment's students share."""
    assignment = _owned_assignment(db, professor, assignment_id)
    return _insights(db, "assignment", assignment.id, assignment.title, [assignment.id])


def _insights(
    db: Session,
    scope: str,
    scope_id: uuid.UUID,
    title: str,
    assignment_ids: list[uuid.UUID],
) -> ClassInsightsOut:
    summarized = [
        (submission, summary)
        for submission in _submissions(db, assignment_ids)
        if submission.status == SubmissionStatus.SUBMITTED
        and (summary := read_summary(submission)) is not None
    ]
    students = len(summarized)
    if not _enough(summarized):
        return ClassInsightsOut(
            scope=scope,
            id=scope_id,
            title=title,
            students=students,
            misconceptions=None,
            ai_use=None,
            confidence=None,
        )
    return ClassInsightsOut(
        scope=scope,
        id=scope_id,
        title=title,
        students=students,
        misconceptions=_misconceptions(summarized),
        ai_use=_ai_use(db, summarized),
        confidence=_confidence(summarized),
    )


def _misconceptions(
    summarized: list[tuple[Submission, ReasoningSummary]],
) -> list[MisconceptionOut]:
    found = [
        (submission.id, summary.main_misconception.strip())
        for submission, summary in summarized
        if summary.main_misconception and summary.main_misconception.strip()
    ]
    groups = group_misconceptions([text for _, text in found])
    return [
        MisconceptionOut(
            label=group.label,
            count=len(group.members),
            of=len(summarized),
            submission_ids=[found[member][0] for member in group.members],
        )
        for group in groups
    ]


def _ai_use(db: Session, summarized: list[tuple[Submission, ReasoningSummary]]) -> AIUseOut:
    judgments = [
        suggestion.judgment
        for _, summary in summarized
        for concept in summary.ai_suggestions
        for suggestion in concept.suggestions
    ]
    verdicts = [s.evaluation_verdict for s, _ in summarized if s.evaluation_verdict is not None]
    asked = dict(
        db.execute(
            select(ChatMessage.submission_id, func.count())
            .where(
                ChatMessage.submission_id.in_([s.id for s, _ in summarized]),
                ChatMessage.role == "student",
            )
            .group_by(ChatMessage.submission_id)
        ).all()
    )
    per_student = [asked.get(submission.id, 0) for submission, _ in summarized]
    return AIUseOut(
        suggestions=SuggestionCounts(
            **{j.value: judgments.count(j) for j in SuggestionJudgment},
        ),
        verdicts=VerdictCounts(**{v.value: verdicts.count(v) for v in EvaluationVerdict}),
        messages_per_student=[
            MessageBucket(
                label=label,
                students=sum(1 for n in per_student if n >= low and (high is None or n <= high)),
            )
            for label, low, high in MESSAGE_BUCKETS
        ],
    )


def _confidence(summarized: list[tuple[Submission, ReasoningSummary]]) -> list[ConfidenceRow]:
    return [
        ConfidenceRow(
            confidence=level,
            priority=_priority_counts(
                [summary for _, summary in summarized if summary.confidence == level]
            ),
        )
        for level in range(1, 6)
    ]


# Shared


def _priority_counts(summaries: Iterable[ReasoningSummary]) -> PriorityCounts:
    priorities = [summary.review_priority for summary in summaries]
    return PriorityCounts(**{p.value: priorities.count(p) for p in ReviewPriority})


def _enough(items: Iterable[object]) -> bool:
    """Whether a class-level number has enough students behind it to show."""
    return len(list(items)) >= MIN_STUDENTS_FOR_AGGREGATES


def _mentions(messages: Iterable[str]) -> dict[int, int]:
    """How many tutor replies name each question number (a reply counts once per question)."""
    counts: dict[int, int] = {}
    for message in messages:
        for number in {int(n) for n in QUESTION_MENTION.findall(message)}:
            counts[number] = counts.get(number, 0) + 1
    return counts


def _tutor_messages(db: Session, submission_ids: list[uuid.UUID]) -> list[str]:
    if not submission_ids:
        return []
    return list(
        db.scalars(
            select(ChatMessage.content).where(
                ChatMessage.submission_id.in_(submission_ids), ChatMessage.role == "assistant"
            )
        )
    )


def _submissions(db: Session, assignment_ids: list[uuid.UUID]) -> list[Submission]:
    if not assignment_ids:
        return []
    return list(db.scalars(select(Submission).where(Submission.assignment_id.in_(assignment_ids))))


def _enrolled(db: Session, course_id: uuid.UUID) -> list[uuid.UUID]:
    return list(db.scalars(select(Enrollment.student_id).where(Enrollment.course_id == course_id)))


def _owned_assignment(db: Session, professor: CurrentUser, assignment_id: uuid.UUID) -> Assignment:
    assignment = db.scalar(
        select(Assignment)
        .join(Course, Course.id == Assignment.course_id)
        .where(Assignment.id == assignment_id, Course.professor_id == uuid.UUID(professor.id))
    )
    if assignment is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ASSIGNMENT_NOT_FOUND)
    return assignment


def _aware(moment: datetime) -> datetime:
    # SQLite (the tests' database) drops the time zone; Postgres keeps it.
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)
