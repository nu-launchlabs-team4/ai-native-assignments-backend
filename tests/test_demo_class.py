from datetime import UTC

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.analytics import service as analytics
from app.assignments.models import Assignment
from app.core.constants import ReviewPriority, Role, SubmissionStatus
from app.core.security import CurrentUser
from app.demo_class import CLASSMATES, DUE_AT
from app.review.service import read_summary
from app.seed import seed
from app.submissions.models import Submission
from app.users.models import User
from tests.test_seed import PASSWORD, FakeAuthAdmin


def seeded(db: Session) -> tuple[CurrentUser, Assignment]:
    result = seed(db, FakeAuthAdmin(), PASSWORD)
    assignment = db.get(Assignment, result.assignment_id)
    assert assignment is not None
    return CurrentUser(id=str(result.professor_id), role=Role.PROFESSOR), assignment


def test_demo_class_uses_only_example_accounts(db_session: Session) -> None:
    seeded(db_session)

    emails = list(db_session.scalars(select(User.email)))
    assert len(emails) == 4 + len(CLASSMATES)
    assert all(email.endswith("@example.com") for email in emails)


def test_demo_class_has_submitted_in_progress_and_late_work(db_session: Session) -> None:
    _, assignment = seeded(db_session)

    submissions = list(db_session.scalars(select(Submission)))
    submitted = [s for s in submissions if s.status == SubmissionStatus.SUBMITTED]
    assert len(submitted) == 7
    assert len(submissions) - len(submitted) == 2
    late = [s for s in submitted if s.submitted_at and s.submitted_at.replace(tzinfo=UTC) > DUE_AT]
    assert len(late) == 2
    assert assignment.due_at is not None
    summaries = [read_summary(s) for s in submitted]
    assert all(summary is not None and summary.priority_reasons for summary in summaries)


def test_overview_shows_real_numbers(db_session: Session) -> None:
    professor, assignment = seeded(db_session)

    overview = analytics.overview(db_session, professor, assignment.id)

    # 3 demo students who haven't started, plus the 9 classmates.
    assert overview.funnel.enrolled == 12
    assert overview.funnel.started == 9
    assert overview.funnel.submitted == 7
    assert overview.review_priority is not None
    assert overview.review_priority.needs_conversation == 1
    assert overview.review_priority.worth_reviewing == 2
    assert overview.timing is not None and overview.timing.late == 2
    assert overview.median_seconds_per_step is not None
    assert overview.median_seconds_per_step.revise > 0
    first = overview.questions[0]
    assert first.changed_in_revision is not None and first.changed_in_revision > 0
    assert first.tutor_mentions > 0


def test_class_insights_show_shared_misconceptions_and_ai_use(db_session: Session) -> None:
    professor, assignment = seeded(db_session)

    insights = analytics.assignment_insights(db_session, professor, assignment.id)

    assert insights.students == 7
    assert insights.misconceptions is not None
    assert len(insights.misconceptions) >= 2
    assert insights.misconceptions[0].count == 3
    assert insights.ai_use is not None
    assert sum(insights.ai_use.suggestions.model_dump().values()) > 0
    assert insights.confidence is not None


def test_attention_lists_the_students_worth_a_look(db_session: Session) -> None:
    professor, _ = seeded(db_session)

    items = analytics.attention(db_session, professor).items

    priorities = [item.review_priority for item in items if item.kind == "review"]
    assert priorities[0] == ReviewPriority.NEEDS_CONVERSATION
    assert priorities.count(ReviewPriority.WORTH_REVIEWING) == 2


def test_rerunning_the_seed_adds_nothing_twice(db_session: Session) -> None:
    auth = FakeAuthAdmin()
    seed(db_session, auth, PASSWORD)
    first = db_session.scalar(select(func.count()).select_from(Submission))

    seed(db_session, auth, PASSWORD)

    assert db_session.scalar(select(func.count()).select_from(Submission)) == first
    assert db_session.scalar(select(func.count()).select_from(User)) == 4 + len(CLASSMATES)
