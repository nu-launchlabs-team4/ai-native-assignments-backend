"""Tests for an assignment's due date and points (#80)."""

import uuid
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.constants import Role
from tests.conftest import enroll
from tests.test_assignments import assignment_body, create_course

LoginAs = Callable[[Role, str], None]
PROFESSOR_ID = str(uuid.uuid4())
STUDENT_ID = str(uuid.uuid4())


def create(api: TestClient, login_as: LoginAs, **fields: Any) -> tuple[str, Any]:
    login_as(Role.PROFESSOR, PROFESSOR_ID)
    course_id = create_course(api)
    return course_id, api.post("/assignments", json={**assignment_body(course_id), **fields})


def test_an_assignment_is_due_with_points(api: TestClient, login_as: LoginAs) -> None:
    _, response = create(api, login_as, due_at="2026-12-08T14:59:00-05:00", points=5)

    assert response.status_code == 201
    assert response.json()["due_at"] == "2026-12-08T19:59:00Z"
    assert response.json()["points"] == 5


def test_both_are_optional(api: TestClient, login_as: LoginAs) -> None:
    _, response = create(api, login_as)

    assert (response.json()["due_at"], response.json()["points"]) == (None, None)


def test_editing_a_draft_changes_and_clears_them(api: TestClient, login_as: LoginAs) -> None:
    course_id, response = create(api, login_as, due_at="2026-12-08T14:59:00Z", points=5)
    assignment_id = response.json()["id"]

    changed = api.patch(
        f"/assignments/{assignment_id}",
        json={**assignment_body(course_id), "due_at": "2026-12-10T12:00:00Z", "points": 10},
    ).json()
    cleared = api.patch(f"/assignments/{assignment_id}", json=assignment_body(course_id)).json()

    assert (changed["due_at"], changed["points"]) == ("2026-12-10T12:00:00Z", 10)
    assert (cleared["due_at"], cleared["points"]) == (None, None)


@pytest.mark.parametrize(
    "fields",
    [
        # Without a time zone, "2:59 PM" could be anywhere, so it's refused.
        {"due_at": "2026-12-08T14:59:00"},
        {"points": -1},
        {"points": 10_001},
    ],
)
def test_unclear_dates_and_points_out_of_range_are_refused(
    api: TestClient, login_as: LoginAs, fields: dict[str, Any]
) -> None:
    _, response = create(api, login_as, **fields)

    assert response.status_code == 422


def test_students_see_them_in_their_assignment_list(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    course_id, response = create(api, login_as, due_at="2026-12-08T19:59:00Z", points=5)
    api.post(f"/assignments/{response.json()['id']}/publish")
    enroll(db_session, course_id, STUDENT_ID)

    login_as(Role.STUDENT, STUDENT_ID)
    [item] = api.get("/student/assignments").json()

    assert item["due_at"] == "2026-12-08T19:59:00Z"
    assert item["points"] == 5
