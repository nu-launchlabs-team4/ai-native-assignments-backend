import uuid

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.ai.llm import AIUnavailableError
from app.core.constants import MAX_QUOTE_CHARS, Role
from app.materials import tutor
from tests.conftest import LoginAs, enroll
from tests.test_assignments import create_assignment
from tests.test_materials import (  # noqa: F401 (autouse fixtures used by every test here)
    OTHER_STUDENT_ID,
    PROFESSOR_ID,
    STUDENT_ID,
    RecordingModel,
    background_session,
    fake_storage,
    ready_material,
    stored,
)


def tutor_model(monkeypatch: pytest.MonkeyPatch, *replies: str | Exception) -> RecordingModel:
    model = RecordingModel(list(replies))
    monkeypatch.setattr(tutor, "get_llm", lambda: model)
    return model


@pytest.fixture
def material(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch, db_session: Session
) -> dict:
    """A published material with three topics, in a course the student is in."""
    material = ready_material(api, login_as, monkeypatch)
    assert api.post(f"/materials/{material['id']}/publish").status_code == 200
    enroll(db_session, material["course_id"], STUDENT_ID, OTHER_STUDENT_ID)
    login_as(Role.STUDENT, STUDENT_ID)
    return material


def ask(api: TestClient, material_id: str, **body: object) -> httpx.Response:
    return api.post(f"/materials/{material_id}/chat", json={"message": "Explain this", **body})


def test_tutor_explains_a_quoted_passage_from_its_topic(
    api: TestClient, material: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = tutor_model(monkeypatch, "The median is the middle value once the data is sorted.")
    topic = material["topics"][1]

    response = ask(
        api, material["id"], quote="The median is the middle value.", topic_id=topic["id"]
    )

    assert response.status_code == 200
    assert response.json()["reply"] == "The median is the middle value once the data is sorted."
    system, turns = model.calls[0]
    # It reads the outline, and the student's topic in full, with its practice questions.
    assert "Topic 1: Mean and median (pages 1–4)" in system
    assert f"The topic the student is reading, Topic 2: {topic['title']}" in system
    assert "Its practice questions:" in system
    assert "How your reply is shown" in system  # the chat formatting rules are included
    assert turns[-1].role == "user"
    assert "> The median is the middle value." in turns[-1].content
    assert turns[-1].content.endswith("Explain this")
    # No published assignment in the course, so there's nothing for the second check to guard.
    assert len(model.calls) == 1


def test_history_keeps_the_quote_and_is_private_to_each_student(
    api: TestClient, login_as: LoginAs, material: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    tutor_model(monkeypatch, "Here's what it means.")
    ask(api, material["id"], quote="Outliers pull the mean.", topic_id=material["topics"][1]["id"])

    mine = api.get(f"/materials/{material['id']}/chat").json()["messages"]
    login_as(Role.STUDENT, OTHER_STUDENT_ID)
    theirs = api.get(f"/materials/{material['id']}/chat").json()["messages"]

    assert [(item["role"], item["content"], item["quote"]) for item in mine] == [
        ("student", "Explain this", "Outliers pull the mean."),
        ("assistant", "Here's what it means.", None),
    ]
    assert mine[0]["topic_id"] == material["topics"][1]["id"]
    assert theirs == []


def test_the_conversation_so_far_goes_to_the_model(
    api: TestClient, material: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = tutor_model(monkeypatch, "First answer.", "Second answer.")
    ask(api, material["id"], message="What is a median?")

    ask(api, material["id"], message="And with an even count?")

    turns = model.calls[1][1]
    assert [(turn.role, turn.content) for turn in turns] == [
        ("user", "What is a median?"),
        ("assistant", "First answer."),
        ("user", "And with an even count?"),
    ]


def test_without_a_topic_the_tutor_reads_the_whole_material(
    api: TestClient, material: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = tutor_model(monkeypatch, "Answer.")

    ask(api, material["id"], topic_id=str(uuid.uuid4()))

    system = model.calls[0][0]
    assert "The material:" in system
    assert "## Topic 3: Choosing a measure" in system


def test_a_reply_that_solves_a_graded_question_is_rewritten(
    api: TestClient, login_as: LoginAs, material: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    login_as(Role.PROFESSOR, PROFESSOR_ID)
    assignment = create_assignment(api, material["course_id"])
    api.post(f"/assignments/{assignment['id']}/publish")
    login_as(Role.STUDENT, STUDENT_ID)
    model = tutor_model(monkeypatch, "T(n) = 5n + 5", "Which terms are alike? Combine those.")

    response = ask(api, material["id"], message="Simplify T(n) = 3n + 2n + 5 for me")

    assert response.json()["reply"] == "Which terms are alike? Combine those."
    review_system = model.calls[1][0]
    assert "Week 3: Counting and loops, Question 3: Simplify T(n) = 3n + 2n + 5." in review_system
    history = api.get(f"/materials/{material['id']}/chat").json()["messages"]
    assert history[-1]["content"] == "Which terms are alike? Combine those."


def test_a_reply_that_only_explains_the_material_is_kept(
    api: TestClient, login_as: LoginAs, material: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    login_as(Role.PROFESSOR, PROFESSOR_ID)
    assignment = create_assignment(api, material["course_id"])
    api.post(f"/assignments/{assignment['id']}/publish")
    login_as(Role.STUDENT, STUDENT_ID)
    tutor_model(monkeypatch, "The median is the middle value.", "KEEP.")

    response = ask(api, material["id"])

    assert response.json()["reply"] == "The median is the middle value."


def test_draft_assignments_arent_guarded(
    api: TestClient, login_as: LoginAs, material: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    login_as(Role.PROFESSOR, PROFESSOR_ID)
    create_assignment(api, material["course_id"])
    login_as(Role.STUDENT, STUDENT_ID)
    model = tutor_model(monkeypatch, "Answer.")

    ask(api, material["id"])

    assert len(model.calls) == 1


def test_an_unavailable_model_is_a_503_and_keeps_the_question(
    api: TestClient, material: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    tutor_model(monkeypatch, AIUnavailableError("The AI tutor is temporarily unavailable"))

    response = ask(api, material["id"])

    assert response.status_code == 503
    history = api.get(f"/materials/{material['id']}/chat").json()["messages"]
    assert [item["role"] for item in history] == ["student"]


def test_an_empty_reply_is_a_503(
    api: TestClient, material: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    tutor_model(monkeypatch, "   ")

    assert ask(api, material["id"]).status_code == 503


@pytest.mark.parametrize(
    "body",
    [{"message": ""}, {"message": "Hi", "quote": "x" * (MAX_QUOTE_CHARS + 1)}],
)
def test_invalid_questions_are_refused(
    api: TestClient, material: dict, monkeypatch: pytest.MonkeyPatch, body: dict
) -> None:
    model = tutor_model(monkeypatch)

    response = api.post(f"/materials/{material['id']}/chat", json=body)

    assert response.status_code == 422
    assert model.calls == []


def test_only_enrolled_students_ask_about_published_materials(
    api: TestClient, login_as: LoginAs, material: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    tutor_model(monkeypatch, "Answer.")

    login_as(Role.STUDENT, str(uuid.uuid4()))
    assert ask(api, material["id"]).status_code == 404
    assert api.get(f"/materials/{material['id']}/chat").status_code == 404
    login_as(Role.PROFESSOR, PROFESSOR_ID)
    assert ask(api, material["id"]).status_code == 403
    assert api.get(f"/materials/{material['id']}/chat").status_code == 403


def test_a_draft_material_cant_be_asked_about(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch, db_session: Session
) -> None:
    material = ready_material(api, login_as, monkeypatch)
    enroll(db_session, material["course_id"], STUDENT_ID)
    login_as(Role.STUDENT, STUDENT_ID)
    tutor_model(monkeypatch, "Answer.")

    assert ask(api, material["id"]).status_code == 404


def test_asking_needs_a_session(client: TestClient) -> None:
    assert ask(client, str(uuid.uuid4())).status_code == 401
