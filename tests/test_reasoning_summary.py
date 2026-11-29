"""Tests for the reasoning summary the professor reads first (#12)."""

import json
import uuid
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.ai import summary as summaries
from app.ai.llm import AIUnavailableError
from app.core.constants import Role
from app.submissions.models import Submission
from tests.test_ai import RecordingModel
from tests.test_review import submitted
from tests.test_submissions import PROFESSOR_ID, all_answers, finish_attempt, make_assignment, start

LoginAs = Callable[[Role, str], None]

DRAFT = {
    "initial_approach": "Loop over the text and count the vowels.",
    "main_misconception": "Thought upper-case vowels didn't count.",
    "ai_suggestions": [
        {
            "concept": "Edge cases",
            "suggestions": [{"text": "Handle the empty string", "judgment": "accepted"}],
        }
    ],
    "revision_change": "Added an empty-string check after the tutor's hint.",
    "test_cases": ["count_vowels('') == 0"],
    "interview_synthesis": "Explained the loop and the new check in their own words.",
    "review_priority": "routine",
    "priority_reasons": ["The interview answers match the revised code."],
}


def use_model(monkeypatch: pytest.MonkeyPatch, replies: list[str]) -> RecordingModel:
    model = RecordingModel(replies)
    monkeypatch.setattr(summaries, "get_llm", lambda: model)
    return model


def review(api: TestClient, login_as: LoginAs, submission: dict[str, Any]) -> dict[str, Any]:
    login_as(Role.PROFESSOR, PROFESSOR_ID)
    return api.get(f"/submissions/{submission['id']}/review").json()


def test_submitting_writes_the_summary_from_the_students_trail(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = use_model(monkeypatch, [json.dumps(DRAFT)])
    assignment = make_assignment(api, login_as, db_session)

    finished = submitted(api, login_as, assignment)

    summary = review(api, login_as, finished)["summary"]
    # The student's own rating and declaration come from the submission, not the model.
    assert summary == {**DRAFT, "confidence": 3, "ai_declaration": "Used only this app's AI tutor."}
    system, _ = model.calls[0]
    assert "Never output a score, a probability, a percentage or a label about cheating" in system
    assert "Student's original attempt" in system
    assert "Student: Is my loop right?" in system
    assert "Q: Why a loop?\nA: It reads each char." in system
    assert "The student's AI declaration: Used only this app's AI tutor." in system


def test_the_model_cant_add_a_score_or_overwrite_the_students_own_answers(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    extra = {**DRAFT, "cheating_probability": 0.9, "confidence": 5, "ai_declaration": "None"}
    use_model(monkeypatch, [f"Here is the summary:\n{json.dumps(extra)}\nThanks!"])
    assignment = make_assignment(api, login_as, db_session)

    summary = review(api, login_as, submitted(api, login_as, assignment))["summary"]

    assert "cheating_probability" not in summary
    assert summary["confidence"] == 3
    assert summary["ai_declaration"] == "Used only this app's AI tutor."


def test_an_unreadable_reply_is_tried_again(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = use_model(monkeypatch, ["Sorry, here's prose instead.", json.dumps(DRAFT)])
    assignment = make_assignment(api, login_as, db_session)

    summary = review(api, login_as, submitted(api, login_as, assignment))["summary"]

    assert len(model.calls) == 2
    assert summary["review_priority"] == "routine"


def test_a_reply_that_stays_unreadable_sends_the_professor_to_the_trail(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_model(monkeypatch, ["not json", json.dumps({**DRAFT, "priority_reasons": []})])
    assignment = make_assignment(api, login_as, db_session)

    summary = review(api, login_as, submitted(api, login_as, assignment))["summary"]

    assert summary["review_priority"] == "worth_reviewing"
    assert summary["priority_reasons"] == [summaries.NO_SUMMARY_REASON]
    assert summary["initial_approach"] == "Loop over the text and count vowels."
    assert summary["test_cases"] == ["count_vowels('') == 0"]


def unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    class Unavailable:
        def reply(self, system: str, turns: list[Any], max_tokens: int) -> str:
            raise AIUnavailableError("The AI tutor is temporarily unavailable")

    monkeypatch.setattr(summaries, "get_llm", lambda: Unavailable())


def test_submitting_still_works_when_the_model_is_down(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    unavailable(monkeypatch)
    assignment = make_assignment(api, login_as, db_session)

    finished = submitted(api, login_as, assignment)

    assert finished["status"] == "submitted"
    assert review(api, login_as, finished)["summary"] is None


def test_the_professor_can_write_the_summary_again(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    unavailable(monkeypatch)
    assignment = make_assignment(api, login_as, db_session)
    finished = submitted(api, login_as, assignment)
    use_model(monkeypatch, [json.dumps(DRAFT)])
    login_as(Role.PROFESSOR, PROFESSOR_ID)

    response = api.post(f"/submissions/{finished['id']}/summary")

    assert response.status_code == 200
    assert response.json()["summary"]["review_priority"] == "routine"
    row = db_session.get(Submission, uuid.UUID(finished["id"]))
    assert row is not None and row.summary is not None


def test_writing_again_while_the_model_is_down_is_a_503(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_model(monkeypatch, [json.dumps(DRAFT)])
    assignment = make_assignment(api, login_as, db_session)
    finished = submitted(api, login_as, assignment)
    unavailable(monkeypatch)
    login_as(Role.PROFESSOR, PROFESSOR_ID)

    response = api.post(f"/submissions/{finished['id']}/summary")

    assert response.status_code == 503
    # The earlier summary is kept.
    assert review(api, login_as, finished)["summary"]["review_priority"] == "routine"


def test_the_summary_waits_until_the_student_submits(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    assignment = make_assignment(api, login_as, db_session)
    submission = start(api, login_as, assignment)
    finish_attempt(api, submission["id"], all_answers(assignment))
    login_as(Role.PROFESSOR, PROFESSOR_ID)

    response = api.post(f"/submissions/{submission['id']}/summary")

    assert response.status_code == 409
    assert response.json()["error"]["message"] == (
        "The summary is written after the student submits"
    )


def test_only_the_courses_professor_can_write_it(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    assignment = make_assignment(api, login_as, db_session)
    finished = submitted(api, login_as, assignment)

    login_as(Role.PROFESSOR, str(uuid.uuid4()))
    assert api.post(f"/submissions/{finished['id']}/summary").status_code == 404
    login_as(Role.STUDENT, str(uuid.uuid4()))
    assert api.post(f"/submissions/{finished['id']}/summary").status_code == 403


@pytest.mark.parametrize(
    "reply",
    ["", "no json here", '{"initial_approach": "only this"}', "{not valid json}"],
)
def test_parse_summary_refuses_what_isnt_a_full_summary(reply: str) -> None:
    assert summaries.parse_summary(reply) is None
