"""Why each revised answer changed, and going straight to revising when Evaluate is off."""

import uuid
from collections.abc import Callable

from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.assignments.models import Assignment
from app.core.constants import Role
from tests.test_submissions import (
    PROFESSOR_ID,
    all_answers,
    finish_attempt,
    make_assignment,
    question_ids,
    start,
)

LoginAs = Callable[[Role, str], None]
EVALUATION = {"verdict": "partly_correct", "test_case": "count_vowels('A') == 1"}


def revising(api: TestClient, login_as: LoginAs, db_session: Session) -> tuple[dict, dict]:
    """A submission in the revise step, its code answer changed and its text answer not."""
    assignment = make_assignment(api, login_as, db_session)
    submission = start(api, login_as, assignment)
    finish_attempt(api, submission["id"], all_answers(assignment))
    api.post(f"/submissions/{submission['id']}/evaluation", json=EVALUATION)
    code_id = question_ids(assignment)[0]
    api.put(
        f"/submissions/{submission['id']}/revision/answers",
        json={"answers": {code_id: "def count_vowels(t):\n    return 0"}},
    )
    return assignment, submission


def test_a_changed_answer_needs_a_reason(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    _, submission = revising(api, login_as, db_session)

    response = api.post(f"/submissions/{submission['id']}/revision", json={"reasons": {}})

    assert response.status_code == 422
    assert response.json()["error"]["message"] == "Say why you changed question 1"


def test_only_changed_answers_keep_a_reason(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    assignment, submission = revising(api, login_as, db_session)
    code_id, text_id, _ = question_ids(assignment)

    response = api.post(
        f"/submissions/{submission['id']}/revision",
        json={"reasons": {code_id: "  Capitals weren't counted.  ", text_id: "Not changed."}},
    )

    assert response.status_code == 200, response.text
    assert response.json()["revision_reasons"] == {code_id: "Capitals weren't counted."}


def test_the_trail_shows_why_an_answer_changed(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    assignment, submission = revising(api, login_as, db_session)
    code_id = question_ids(assignment)[0]
    api.post(
        f"/submissions/{submission['id']}/revision",
        json={"reasons": {code_id: "Capitals weren't counted."}},
    )

    login_as(Role.PROFESSOR, PROFESSOR_ID)
    trail = api.get(f"/submissions/{submission['id']}/trail").json()

    revision = next(entry for entry in trail["entries"] if entry["kind"] == "revision")
    assert [answer["reason"] for answer in revision["answers"]] == [
        "Capitals weren't counted.",
        None,
        None,
    ]


def test_with_evaluate_on_the_student_cant_skip_it(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    assignment = make_assignment(api, login_as, db_session)
    submission = start(api, login_as, assignment)
    finish_attempt(api, submission["id"], all_answers(assignment))

    response = api.post(f"/submissions/{submission['id']}/revision/start")

    assert response.status_code == 409
    assert assignment["evaluate_step"] is True


def test_with_evaluate_off_the_student_goes_from_feedback_to_revising(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    assignment = make_assignment(api, login_as, db_session)
    db_session.execute(
        update(Assignment)
        .where(Assignment.id == uuid.UUID(assignment["id"]))
        .values(evaluate_step=False)
    )
    db_session.commit()
    submission = start(api, login_as, assignment)
    finish_attempt(api, submission["id"], all_answers(assignment))

    response = api.post(f"/submissions/{submission['id']}/revision/start")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["current_step"] == "revise"
    assert body["evaluation_verdict"] is None
    assert body["revision_answers"] == body["attempt_answers"]
