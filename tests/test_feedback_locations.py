"""Tests for where tutor replies point in the student's code (#85)."""

import json
import uuid
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.ai import locations as feedback_locations
from app.ai import service
from app.ai.llm import AIUnavailableError, Turn
from app.core.constants import AnswerType, Role
from tests.test_ai import mock_llm
from tests.test_submissions import all_answers, finish_attempt, make_assignment, start

LoginAs = Callable[[Role, str], None]
REPLY = "In Question 1, look at line 2: what does it count?"


@pytest.fixture
def chatting(api: TestClient, login_as: LoginAs, db_session: Session) -> dict[str, Any]:
    """A submission past its attempt, so the tutor is open. Question 1 is code (3 lines)."""
    assignment = make_assignment(api, login_as, db_session)
    submission = start(api, login_as, assignment)
    finish_attempt(api, submission["id"], all_answers(assignment))
    return {"submission": submission, "code_id": assignment["questions"][0]["id"]}


def chat(api: TestClient, chatting: dict[str, Any]) -> Any:
    url = f"/ai/submissions/{chatting['submission']['id']}/chat"
    return api.post(url, json={"message": "Where is my bug?"})


def located(*items: dict[str, Any]) -> str:
    return json.dumps({"locations": list(items)})


def test_a_reply_that_names_a_line_comes_with_its_location(
    api: TestClient, chatting: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    note = "  What   does this line count, exactly?  "
    model = mock_llm(
        monkeypatch,
        [REPLY, REPLY, located({"question": 1, "start_line": 2, "end_line": 2, "note": note})],
    )

    response = chat(api, chatting)

    expected = {
        "question_id": chatting["code_id"],
        "start_line": 2,
        "end_line": 2,
        "note": "What does this line count, exactly?",
        "file": None,
    }
    assert response.json()["locations"] == [expected]
    # Saved with the message, so a reload shows the same highlights.
    history = api.get(f"/ai/submissions/{chatting['submission']['id']}/chat").json()["messages"]
    assert history[-1]["locations"] == [expected]
    assert history[0]["locations"] == []
    # The locations call reads the final reply next to the numbered code, and never gives a fix.
    system, turns = model.calls[2]
    assert "Never the fix" in system
    assert "Question 1:\n1 | def count_vowels(text):" in system
    assert turns == [Turn(role="user", content=f"The tutor's reply:\n{REPLY}")]


def test_a_reply_without_a_line_number_costs_no_extra_call(
    api: TestClient, chatting: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    general = "What happens with an empty string?"
    model = mock_llm(monkeypatch, [general, general])

    response = chat(api, chatting)

    assert response.json()["locations"] == []
    assert len(model.calls) == 2


def test_the_reply_still_arrives_when_finding_locations_fails(
    api: TestClient, chatting: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    class FailsThird:
        def reply(self, system: str, turns: list[Turn], max_tokens: int) -> str:
            calls.append(system)
            if len(calls) == 3:
                raise AIUnavailableError("down")
            return REPLY

    monkeypatch.setattr(service, "get_llm", lambda: FailsThird())

    response = chat(api, chatting)

    assert response.status_code == 200
    assert response.json()["reply"] == REPLY
    assert response.json()["locations"] == []


# Checking each location against the student's code


def code_question(position: int = 1, kind: AnswerType = AnswerType.CODE) -> Any:
    return SimpleNamespace(id=uuid.uuid4(), position=position, answer_type=kind)


@pytest.mark.parametrize(
    "item",
    [
        {"question": 1, "start_line": 0, "end_line": 1, "note": "n"},  # no line 0
        {"question": 1, "start_line": 2, "end_line": 9, "note": "n"},  # past the end
        {"question": 1, "start_line": 3, "end_line": 2, "note": "n"},  # backwards
        {"question": 2, "start_line": 1, "end_line": 1, "note": "n"},  # not a code question
        {"question": 1, "start_line": 1, "end_line": 1, "note": "  "},  # no note
        {"question": True, "start_line": 1, "end_line": 1, "note": "n"},  # not a number
        {"question": "1", "start_line": 1, "end_line": 1, "note": "n"},
    ],
)
def test_locations_that_dont_fit_the_code_are_dropped(item: dict[str, Any]) -> None:
    code = [(code_question(), "a = 1\nb = 2\nc = 3")]

    assert feedback_locations.parse_locations(located(item), code) == []


def test_at_most_five_locations_without_repeats() -> None:
    code = [(code_question(), "\n".join(f"x{n} = {n}" for n in range(10)))]
    items = [{"question": 1, "start_line": n, "end_line": n, "note": "Look"} for n in range(1, 9)]

    found = feedback_locations.parse_locations(located(items[0], *items), code)

    assert [location["start_line"] for location in found] == [1, 2, 3, 4, 5]


def test_a_project_location_names_a_file_that_exists() -> None:
    project = code_question(kind=AnswerType.CODE_PROJECT)
    files = json.dumps({"jsontree/JsonString.java": "class A {\n}\n", "notes.txt": "one line"})
    code = [(project, files)]

    found = feedback_locations.parse_locations(
        located(
            {
                "question": 1,
                "file": "jsontree/JsonString.java",
                "start_line": 1,
                "end_line": 2,
                "note": "a",
            },
            {"question": 1, "file": "missing.java", "start_line": 1, "end_line": 1, "note": "b"},
            {"question": 1, "file": "notes.txt", "start_line": 2, "end_line": 2, "note": "c"},
            {"question": 1, "file": None, "start_line": 1, "end_line": 1, "note": "d"},
        ),
        code,
    )

    assert [(f["file"], f["note"]) for f in found] == [("jsontree/JsonString.java", "a")]


def test_long_notes_are_cut_to_one_short_line() -> None:
    code = [(code_question(), "a = 1")]
    note = "Look here\n" + "x" * 300

    [found] = feedback_locations.parse_locations(
        located({"question": 1, "start_line": 1, "end_line": 1, "note": note}), code
    )

    assert len(str(found["note"])) == feedback_locations.MAX_NOTE_CHARS
    assert "\n" not in str(found["note"])


def test_an_unreadable_reply_gives_no_locations() -> None:
    assert feedback_locations.parse_locations("not json", [(code_question(), "a")]) == []
