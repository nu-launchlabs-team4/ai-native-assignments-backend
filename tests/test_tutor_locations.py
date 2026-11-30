"""Tests for the tutor naming the question and line it means (#84)."""

import uuid
from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.assignments.models import Assignment
from app.core.constants import HelpLevel, Role
from app.submissions.answers import numbered
from tests.test_ai import mock_llm
from tests.test_submissions import all_answers, finish_attempt, make_assignment, start

LoginAs = Callable[[Role, str], None]


def test_code_is_numbered_by_line() -> None:
    assert numbered("def f(t):\n    return t") == "1 | def f(t):\n2 |     return t"


def test_numbers_line_up_past_nine_lines() -> None:
    lines = numbered("\n".join(f"x{n}" for n in range(1, 11))).split("\n")

    assert lines[0] == " 1 | x1"
    assert lines[9] == "10 | x10"


def test_empty_code_says_so() -> None:
    assert numbered("  \n") == "(no code yet)"


@pytest.mark.parametrize("help_level", list(HelpLevel))
def test_every_help_level_names_the_question_and_line(
    api: TestClient,
    login_as: LoginAs,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    help_level: HelpLevel,
) -> None:
    assignment = make_assignment(api, login_as, db_session)
    db_session.execute(
        update(Assignment)
        .where(Assignment.id == uuid.UUID(assignment["id"]))
        .values(help_level=help_level)
    )
    db_session.commit()
    submission = start(api, login_as, assignment)
    finish_attempt(api, submission["id"], all_answers(assignment))
    model = mock_llm(
        monkeypatch,
        ["In Question 1, look at line 2.", "In Question 1, look at line 2.", '{"locations": []}'],
    )

    api.post(f"/ai/submissions/{submission['id']}/chat", json={"message": "Where's my bug?"})

    system, _ = model.calls[0]
    assert 'name the question by its number, such as "In Question 2"' in system
    assert '("line 4")' in system
    assert "Those numbers aren't part of the student's code." in system
    # The student's code reaches the tutor numbered, so "line 2" means the right line.
    assert "Question 1 answer:\n1 | " in system
