"""The tutor's first feedback, written as soon as the attempt is handed in."""

import uuid
from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.models import ChatMessage
from app.core.constants import Role
from tests.test_ai import mock_llm
from tests.test_submissions import STUDENT_ID, all_answers, finish_attempt, make_assignment, start

LoginAs = Callable[[Role, str], None]
FEEDBACK = "Question 1 counts most letters. What happens with capital vowels?"


def feedback_url(submission: dict) -> str:
    return f"/ai/submissions/{submission['id']}/feedback"


def messages(db_session: Session, submission: dict) -> list[ChatMessage]:
    return list(
        db_session.scalars(
            select(ChatMessage)
            .where(ChatMessage.submission_id == uuid.UUID(submission["id"]))
            .order_by(ChatMessage.created_at)
        )
    )


def test_after_the_attempt_the_tutor_writes_its_feedback_without_a_made_up_question(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    assignment = make_assignment(api, login_as, db_session)
    submission = start(api, login_as, assignment)
    finish_attempt(api, submission["id"], all_answers(assignment))
    llm = mock_llm(monkeypatch, [FEEDBACK, "KEEP", "[]", "[]"])

    response = api.post(feedback_url(submission))

    assert response.status_code == 200, response.text
    assert response.json()["reply"] == FEEDBACK
    system, turns = llm.calls[0]
    assert "HINTS" in system
    assert "I just handed in my attempt" in turns[-1].content
    # Only the tutor's reply is saved: the request is the app's, not the student's.
    assert [(m.role, m.content) for m in messages(db_session, submission)] == [
        ("assistant", FEEDBACK)
    ]


def test_asking_again_returns_the_same_feedback_without_another_call(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    assignment = make_assignment(api, login_as, db_session)
    submission = start(api, login_as, assignment)
    finish_attempt(api, submission["id"], all_answers(assignment))
    llm = mock_llm(monkeypatch, [FEEDBACK, "KEEP", "[]", "[]"])
    first = api.post(feedback_url(submission)).json()
    calls = len(llm.calls)

    again = api.post(feedback_url(submission))

    assert again.json()["message_id"] == first["message_id"]
    assert len(llm.calls) == calls
    assert len(messages(db_session, submission)) == 1


def test_before_the_attempt_there_is_no_feedback_to_give(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    assignment = make_assignment(api, login_as, db_session)
    submission = start(api, login_as, assignment)
    mock_llm(monkeypatch, [FEEDBACK])

    response = api.post(feedback_url(submission))

    assert response.status_code == 409
    assert "Hand in your attempt first" in response.json()["error"]["message"]


def test_only_the_submissions_student_gets_feedback(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    assignment = make_assignment(api, login_as, db_session)
    submission = start(api, login_as, assignment)
    finish_attempt(api, submission["id"], all_answers(assignment))
    mock_llm(monkeypatch, [FEEDBACK, "KEEP", "[]"])

    login_as(Role.STUDENT, str(uuid.uuid4()))
    assert api.post(feedback_url(submission)).status_code == 404
    login_as(Role.PROFESSOR, str(uuid.uuid4()))
    assert api.post(feedback_url(submission)).status_code == 403
    login_as(Role.STUDENT, STUDENT_ID)
