"""Tests for step 5's follow-up questions (backend #11)."""

import uuid
from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.ai import service
from app.ai.llm import AIUnavailableError
from app.ai.models import ChatMessage
from app.core.constants import EvaluationVerdict, Role, Step, SubmissionStatus
from app.submissions.models import Submission
from tests.test_ai import mock_llm
from tests.test_submissions import (
    OTHER_STUDENT_ID,
    all_answers,
    finish_attempt,
    make_assignment,
    start,
)

LoginAs = Callable[[Role, str], None]

QUESTIONS = [
    "Why does your count_vowels loop check each character with `in` rather than a regex?",
    "Your revision added a check for an empty string. What did the original do with ''?",
    "You rejected the tutor's idea of using sum(). What made you keep the explicit loop?",
]


@pytest.fixture
def explain_step(api: TestClient, login_as: LoginAs, db_session: Session) -> dict:
    """A submission in step 5, with a saved attempt, an evaluation and a tutor message."""
    assignment = make_assignment(api, login_as, db_session)
    submission = start(api, login_as, assignment)
    finish_attempt(api, submission["id"], all_answers(assignment))
    row = db_session.get(Submission, uuid.UUID(submission["id"]))
    assert row is not None
    row.current_step = Step.EXPLAIN
    row.evaluation_verdict = EvaluationVerdict.PARTLY_CORRECT
    row.evaluation_test_case = "count_vowels('Sky!') returns 0"
    db_session.add(
        ChatMessage(submission_id=row.id, role="student", content="Is my loop too slow?")
    )
    db_session.commit()
    return submission


def url(submission: dict) -> str:
    return f"/submissions/{submission['id']}/interview-questions"


def test_three_questions_are_written_from_the_students_own_trail(
    api: TestClient, explain_step: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = mock_llm(monkeypatch, ["\n".join(QUESTIONS)])

    response = api.get(url(explain_step))

    assert response.status_code == 200
    assert response.json() == {"questions": QUESTIONS}
    system, turns = model.calls[0]
    assert "Write exactly three questions" in system
    assert "Never ask about honesty, cheating or AI use" in system
    # The trail: the student's answers, their evaluation and their tutor conversation.
    assert "Student's original attempt" in system
    assert "partly correct, backed by this test case: count_vowels('Sky!') returns 0" in system
    assert "Student: Is my loop too slow?" in system
    assert turns[-1].content == "Write the three follow-up questions."


def test_the_questions_are_saved_and_stay_the_same_on_reload(
    api: TestClient, explain_step: dict, monkeypatch: pytest.MonkeyPatch, db_session: Session
) -> None:
    model = mock_llm(monkeypatch, ["\n".join(QUESTIONS), "1. Something else entirely?"])

    first = api.get(url(explain_step)).json()
    again = api.get(url(explain_step)).json()

    assert first == again == {"questions": QUESTIONS}
    assert len(model.calls) == 1
    row = db_session.get(Submission, uuid.UUID(explain_step["id"]))
    assert row is not None and row.interview_questions == QUESTIONS


def test_the_saved_questions_are_still_readable_after_submitting(
    api: TestClient, explain_step: dict, monkeypatch: pytest.MonkeyPatch, db_session: Session
) -> None:
    mock_llm(monkeypatch, ["\n".join(QUESTIONS)])
    api.get(url(explain_step))
    row = db_session.get(Submission, uuid.UUID(explain_step["id"]))
    assert row is not None
    row.status = SubmissionStatus.SUBMITTED
    db_session.commit()

    assert api.get(url(explain_step)).json() == {"questions": QUESTIONS}


def test_numbering_and_blank_lines_are_dropped_and_short_replies_topped_up(
    api: TestClient, explain_step: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    mock_llm(monkeypatch, [f"Here you go:\n\n1. {QUESTIONS[0]}\n- {QUESTIONS[1]}\n"])

    questions = api.get(url(explain_step)).json()["questions"]

    assert questions[:2] == QUESTIONS[:2]
    assert questions[2] == service.FALLBACK_QUESTIONS[0]


def test_extra_questions_are_cut_to_three() -> None:
    reply = "\n".join([*QUESTIONS, "What would you do differently next time, and why?"])

    assert service.parse_interview_questions(reply) == QUESTIONS


def test_an_empty_reply_still_gives_three_questions() -> None:
    assert service.parse_interview_questions("") == list(service.FALLBACK_QUESTIONS)


def test_questions_only_come_in_step_5(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = mock_llm(monkeypatch, ["\n".join(QUESTIONS)])
    assignment = make_assignment(api, login_as, db_session)
    submission = start(api, login_as, assignment)

    response = api.get(url(submission))

    assert response.status_code == 409
    assert response.json()["error"]["message"] == "The follow-up questions come in step 5"
    assert model.calls == []


def test_an_unavailable_model_is_a_503_and_saves_nothing(
    api: TestClient, explain_step: dict, monkeypatch: pytest.MonkeyPatch, db_session: Session
) -> None:
    class Unavailable:
        def reply(self, system: str, turns: list, max_tokens: int) -> str:
            raise AIUnavailableError("The AI tutor is temporarily unavailable")

    monkeypatch.setattr(service, "get_llm", lambda: Unavailable())

    response = api.get(url(explain_step))

    assert response.status_code == 503
    assert response.json()["error"]["message"] == "The AI tutor is temporarily unavailable"
    row = db_session.get(Submission, uuid.UUID(explain_step["id"]))
    assert row is not None and row.interview_questions is None


def test_another_students_submission_is_not_found(
    api: TestClient, login_as: LoginAs, explain_step: dict
) -> None:
    login_as(Role.STUDENT, OTHER_STUDENT_ID)

    assert api.get(url(explain_step)).status_code == 404


def test_professors_cant_ask_for_a_students_questions(
    api: TestClient, login_as: LoginAs, explain_step: dict
) -> None:
    from tests.test_submissions import PROFESSOR_ID

    login_as(Role.PROFESSOR, PROFESSOR_ID)

    assert api.get(url(explain_step)).status_code == 403


def test_the_fake_model_still_gives_three_questions(api: TestClient, explain_step: dict) -> None:
    questions = api.get(url(explain_step)).json()["questions"]

    assert len(questions) == 3
    assert all(question.strip() for question in questions)
