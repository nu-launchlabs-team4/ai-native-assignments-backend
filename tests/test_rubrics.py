import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.ai import service as ai_service
from app.core.constants import MAX_RUBRIC_CRITERIA, Role
from tests.conftest import LoginAs, enroll

PROFESSOR_ID = str(uuid.uuid4())
STUDENT_ID = str(uuid.uuid4())

RUBRIC = [
    {
        "title": "Precedence graph correct",
        "description": "An arrow for every conflict",
        "points": 4,
    },
    {"title": "Classification justified", "description": "", "points": 3},
]

Json = dict[str, Any]


def question(**overrides: Any) -> Json:
    return {
        "prompt": "Draw schedule 1's precedence graph and classify it.",
        "answer_type": "text",
        **overrides,
    }


def create(api: TestClient, login_as: LoginAs, questions: list[Json], **fields: Any) -> Any:
    login_as(Role.PROFESSOR, PROFESSOR_ID)
    course = api.post("/courses", json={"title": "Databases"}).json()
    response = api.post(
        "/assignments",
        json={"course_id": course["id"], "title": "HW 10", "questions": questions, **fields},
    )
    return course, response


def start_as_student(
    api: TestClient, login_as: LoginAs, db_session: Session, **fields: Any
) -> Json:
    course, response = create(api, login_as, [question(rubric=RUBRIC)], **fields)
    assignment = response.json()
    api.post(f"/assignments/{assignment['id']}/publish")
    enroll(db_session, course["id"], STUDENT_ID)
    login_as(Role.STUDENT, STUDENT_ID)
    return api.post("/submissions", json={"assignment_id": assignment["id"]}).json()


def test_professor_sets_a_rubric_and_sees_its_points(api: TestClient, login_as: LoginAs) -> None:
    _, response = create(api, login_as, [question(rubric=RUBRIC)])

    assert response.status_code == 201
    body = response.json()
    assert body["questions"][0]["rubric"] == RUBRIC
    assert body["rubric_points_visible"] is False


def test_a_question_without_a_rubric_has_none(api: TestClient, login_as: LoginAs) -> None:
    _, response = create(api, login_as, [question()])

    assert response.json()["questions"][0]["rubric"] is None


@pytest.mark.parametrize(
    "rubric",
    [
        [{"title": "", "points": 2}],
        [{"title": "Graph", "points": -1}],
        [{"title": "Graph", "points": 1001}],
        [{"title": "Graph"}],
        [{"title": f"C{i}", "points": 1} for i in range(MAX_RUBRIC_CRITERIA + 1)],
    ],
    ids=["blank-title", "negative-points", "too-many-points", "no-points", "too-many-criteria"],
)
def test_bad_rubrics_are_refused(api: TestClient, login_as: LoginAs, rubric: list[Json]) -> None:
    _, response = create(api, login_as, [question(rubric=rubric)])

    assert response.status_code == 422


def test_editing_a_draft_changes_its_rubric_and_point_visibility(
    api: TestClient, login_as: LoginAs
) -> None:
    _, response = create(api, login_as, [question(rubric=RUBRIC)])
    assignment = response.json()

    updated = api.patch(
        f"/assignments/{assignment['id']}",
        json={
            "title": "HW 10",
            "rubric_points_visible": True,
            "questions": [question(rubric=RUBRIC[:1])],
        },
    ).json()

    assert updated["rubric_points_visible"] is True
    assert updated["questions"][0]["rubric"] == RUBRIC[:1]


def test_students_see_the_criteria_but_not_the_points(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    submission = start_as_student(api, login_as, db_session)

    rubric = submission["assignment"]["questions"][0]["rubric"]

    assert [c["title"] for c in rubric] == ["Precedence graph correct", "Classification justified"]
    assert all(c["points"] is None for c in rubric)
    # Every later response hides them too.
    again = api.get(f"/submissions/{submission['id']}").json()
    assert all(c["points"] is None for c in again["assignment"]["questions"][0]["rubric"])


def test_students_see_the_points_when_the_professor_shows_them(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    submission = start_as_student(api, login_as, db_session, rubric_points_visible=True)

    assert [c["points"] for c in submission["assignment"]["questions"][0]["rubric"]] == [4, 3]


def test_the_tutor_gets_the_criteria_without_points_and_never_scores(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    submission = start_as_student(api, login_as, db_session)
    question_id = submission["assignment"]["questions"][0]["id"]
    api.put(
        f"/submissions/{submission['id']}/attempt/answers",
        json={"answers": {question_id: "T1 -> T2, so it's serializable."}},
    )
    api.post(
        f"/submissions/{submission['id']}/attempt",
        json={"confidence": 3, "approach_note": "Drew the graph."},
    )
    systems: list[str] = []

    class RecordingModel:
        def reply(self, system: str, turns: list[Any], max_tokens: int) -> str:
            systems.append(system)
            return "The rubric asks you to justify the classification. Where's yours?"

    monkeypatch.setattr(ai_service, "get_llm", lambda: RecordingModel())
    api.post(f"/ai/submissions/{submission['id']}/chat", json={"message": "Am I done?"})

    context = systems[0]
    assert (
        "Precedence graph correct (An arrow for every conflict); Classification justified"
        in context
    )
    assert "Never give a score or a grade." in context
    assert "4" not in context.split("grades question 1 on:")[1].split(".")[0]
