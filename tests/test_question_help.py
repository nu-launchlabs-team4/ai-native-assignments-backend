"""Tests for asking the tutor about the questions during the attempt (backend #97)."""

import uuid
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.ai import service
from app.assignments.models import Assignment
from app.core.constants import AIPolicy, Role
from app.submissions.models import Submission
from tests.test_ai import mock_llm
from tests.test_submissions import (
    CODE_ANSWER,
    PROFESSOR_ID,
    all_answers,
    finish_attempt,
    make_assignment,
    start,
)

LoginAs = Callable[[Role, str], None]
# Names a line, so the feedback tutor would look for locations. Before the attempt it mustn't.
REPLY = "Question 1 asks you to count the vowels in a string. What should line 1 take in?"


@pytest.fixture
def attempting(api: TestClient, login_as: LoginAs, db_session: Session) -> dict[str, Any]:
    """A student in step 1 with their draft answers saved, but not submitted."""
    assignment = make_assignment(api, login_as, db_session)
    submission = start(api, login_as, assignment)
    drafts = api.put(
        f"/submissions/{submission['id']}/attempt/answers",
        json={"answers": all_answers(assignment)},
    )
    assert drafts.status_code == 200
    return {"assignment": assignment, "submission": submission}


def chat(api: TestClient, submission: dict[str, Any], message: str = "What does Q1 mean?") -> Any:
    return api.post(f"/ai/submissions/{submission['id']}/chat", json={"message": message})


def set_assignment(db_session: Session, assignment: dict[str, Any], **values: Any) -> None:
    db_session.execute(
        update(Assignment).where(Assignment.id == uuid.UUID(assignment["id"])).values(**values)
    )
    db_session.commit()


def test_during_the_attempt_the_tutor_explains_the_questions_only(
    api: TestClient, attempting: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    model = mock_llm(monkeypatch, [REPLY, REPLY])

    response = chat(api, attempting["submission"])

    assert response.status_code == 200
    assert response.json()["reply"] == REPLY
    assert response.json()["locations"] == []
    # The question-help prompt and the questions, but none of the student's saved drafts.
    system, _ = model.calls[0]
    assert "only help them understand the questions" in system
    assert "Question 1 (code): Write count_vowels." in system
    assert "count_vowels(text)" not in system
    assert CODE_ANSWER not in system
    assert "approach note" not in system
    # The reviewer holds the reply to explaining the questions; no locations call follows.
    reviewer, turns = model.calls[1]
    assert "may only help them understand the questions" in reviewer
    assert CODE_ANSWER not in turns[0].content
    assert len(model.calls) == 2


def test_after_the_attempt_the_full_tutor_takes_over_the_conversation(
    api: TestClient, attempting: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    mock_llm(monkeypatch, [REPLY, REPLY])
    chat(api, attempting["submission"])
    finish_attempt(api, attempting["submission"]["id"], all_answers(attempting["assignment"]))
    feedback = "In Question 1, look at line 2."
    model = mock_llm(monkeypatch, [feedback, feedback, '{"locations": []}'])

    response = chat(api, attempting["submission"], "Is my code right?")

    assert response.status_code == 200
    system, turns = model.calls[0]
    assert "only help them understand the questions" not in system
    assert "count_vowels(text)" in system
    # It reads the earlier questions-only conversation too.
    assert [turn.content for turn in turns] == ["What does Q1 mean?", REPLY, "Is my code right?"]


@pytest.mark.parametrize(
    "values",
    [{"question_help": False}, {"ai_policy": AIPolicy.PROHIBITED}],
    ids=["question help off", "AI prohibited"],
)
def test_the_tutor_stays_closed_during_the_attempt_when_the_professor_says_so(
    api: TestClient,
    db_session: Session,
    attempting: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    values: dict[str, Any],
) -> None:
    model = mock_llm(monkeypatch, [REPLY, REPLY])
    set_assignment(db_session, attempting["assignment"], **values)

    response = chat(api, attempting["submission"])

    assert response.status_code == 403
    assert response.json()["error"]["message"] == service.CHAT_NOT_AVAILABLE
    assert model.calls == []


def test_question_help_is_an_assignment_setting_on_by_default(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    assignment = make_assignment(api, login_as, db_session, published=False)
    assert assignment["question_help"] is True

    login_as(Role.PROFESSOR, PROFESSOR_ID)
    body = {
        "title": assignment["title"],
        "questions": [{"prompt": "Explain it.", "answer_type": "text"}],
        "question_help": False,
    }
    updated = api.patch(f"/assignments/{assignment['id']}", json=body)

    assert updated.status_code == 200
    assert updated.json()["question_help"] is False


def test_the_trail_and_summary_mark_questions_asked_before_the_attempt(
    api: TestClient,
    login_as: LoginAs,
    db_session: Session,
    attempting: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mock_llm(monkeypatch, [REPLY, REPLY])
    chat(api, attempting["submission"])
    finish_attempt(api, attempting["submission"]["id"], all_answers(attempting["assignment"]))
    mock_llm(monkeypatch, ["Look again.", "Look again."])
    chat(api, attempting["submission"], "Is my code right?")

    login_as(Role.PROFESSOR, PROFESSOR_ID)
    trail = api.get(f"/submissions/{attempting['submission']['id']}/trail").json()["entries"]

    chats = [(entry["step"], entry["content"]) for entry in trail if entry["kind"] == "chat"]
    assert chats == [
        ("attempt", "What does Q1 mean?"),
        ("attempt", REPLY),
        ("feedback", "Is my code right?"),
        ("feedback", "Look again."),
    ]
    # The interview and the summary read them as questions about the task, not as a concern.
    submission = db_session.get(Submission, uuid.UUID(attempting["submission"]["id"]))
    assert submission is not None
    context = service.trail_context(db_session, submission)
    assert "Student (before the attempt, about the questions): What does Q1 mean?" in context
    assert "Student: Is my code right?" in context
