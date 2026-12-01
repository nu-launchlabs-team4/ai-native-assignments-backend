"""Tests for deleting an assignment with its students' work and files (backend #101)."""

import json
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from app.ai.models import ChatMessage
from app.assignments import storage
from app.assignments.models import Assignment, Question
from app.core.config import get_settings
from app.core.constants import Role, Step
from app.sessions.models import WorkSession
from app.submissions.models import StepEntry, Submission
from tests.conftest import enroll

LoginAs = Callable[[Role, str], None]
PROFESSOR_ID = str(uuid.uuid4())
OTHER_PROFESSOR_ID = str(uuid.uuid4())
STUDENT_ID = str(uuid.uuid4())
PDF_PATH = "assignments/a1/handout.pdf"


@pytest.fixture
def removed(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, list[str]]]:
    """Records what storage is asked to delete, as (bucket, paths)."""
    calls: list[tuple[str, list[str]]] = []
    monkeypatch.setattr(storage, "remove", lambda bucket, paths: calls.append((bucket, paths)))
    return calls


@pytest.fixture
def worked_on(api: TestClient, login_as: LoginAs, db_session: Session) -> dict[str, Any]:
    """A published assignment with a PDF and a file question, which a student has worked on:
    answers with a stored file, a tutor chat and a work session."""
    # SQLite only follows ON DELETE rules with this on; Postgres always does.
    db_session.execute(text("PRAGMA foreign_keys=ON"))
    login_as(Role.PROFESSOR, PROFESSOR_ID)
    course = api.post("/courses", json={"title": "Databases"}).json()
    assignment = api.post(
        "/assignments",
        json={
            "course_id": course["id"],
            "title": "HW 10: Concurrency",
            "questions": [
                {"prompt": "Upload your precedence graph.", "answer_type": "file"},
                {"prompt": "Is S1 serializable?", "answer_type": "text"},
            ],
        },
    ).json()
    assignment_id = uuid.UUID(assignment["id"])
    db_session.execute(
        update(Assignment).where(Assignment.id == assignment_id).values(source_pdf=PDF_PATH)
    )
    db_session.commit()
    api.post(f"/assignments/{assignment['id']}/publish")
    enroll(db_session, course["id"], STUDENT_ID)

    login_as(Role.STUDENT, STUDENT_ID)
    submission = api.post("/submissions", json={"assignment_id": assignment["id"]}).json()
    submission_id = uuid.UUID(submission["id"])
    file_q, text_q = (uuid.UUID(q["id"]) for q in assignment["questions"])
    graph = f"{submission_id}/{file_q}/graph.png"
    files = json.dumps([{"path": graph, "name": "graph.png", "caption": "My graph"}])
    db_session.add_all(
        [
            StepEntry(
                submission_id=submission_id, step=Step.ATTEMPT, question_id=file_q, content=files
            ),
            StepEntry(
                submission_id=submission_id, step=Step.REVISE, question_id=file_q, content=files
            ),
            StepEntry(
                submission_id=submission_id, step=Step.ATTEMPT, question_id=text_q, content="Yes"
            ),
            ChatMessage(submission_id=submission_id, role="student", content="What is S1?"),
            WorkSession(submission_id=submission_id),
        ]
    )
    db_session.commit()
    login_as(Role.PROFESSOR, PROFESSOR_ID)
    return {"course": course, "assignment": assignment, "graph": graph}


def count(db_session: Session, model: type) -> int:
    return db_session.scalar(select(func.count()).select_from(model)) or 0


def test_a_professor_deletes_an_assignment_with_all_its_work_and_files(
    api: TestClient,
    db_session: Session,
    worked_on: dict[str, Any],
    removed: list[tuple[str, list[str]]],
) -> None:
    response = api.delete(f"/assignments/{worked_on['assignment']['id']}")

    assert response.status_code == 204
    assert response.content == b""
    assert api.get(f"/assignments/{worked_on['assignment']['id']}").status_code == 404
    for model in (Assignment, Question, Submission, StepEntry, ChatMessage, WorkSession):
        assert count(db_session, model) == 0, model.__name__
    # The course stays.
    assert [c["id"] for c in api.get("/courses").json()] == [worked_on["course"]["id"]]
    # The handout, and the answer file once though both steps list it.
    settings = get_settings()
    assert removed == [
        (settings.supabase_pdf_bucket, [PDF_PATH]),
        (settings.supabase_files_bucket, [worked_on["graph"]]),
    ]


def test_an_assignment_that_built_on_it_stays(
    api: TestClient, db_session: Session, worked_on: dict[str, Any], removed: list[Any]
) -> None:
    later = api.post(
        "/assignments",
        json={
            "course_id": worked_on["course"]["id"],
            "title": "HW 11",
            "previous_assignment_id": worked_on["assignment"]["id"],
            "questions": [{"prompt": "Explain it.", "answer_type": "text"}],
        },
    ).json()
    assert later["previous_assignment_id"] == worked_on["assignment"]["id"]

    api.delete(f"/assignments/{worked_on['assignment']['id']}")

    db_session.expire_all()
    kept = api.get(f"/assignments/{later['id']}")
    assert kept.status_code == 200
    assert kept.json()["previous_assignment_id"] is None


def test_a_storage_failure_still_deletes_the_assignment(
    api: TestClient,
    db_session: Session,
    worked_on: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def fail(bucket: str, paths: list[str]) -> None:
        raise storage.StorageError("Delete failed: ConnectError")

    monkeypatch.setattr(storage, "remove", fail)

    response = api.delete(f"/assignments/{worked_on['assignment']['id']}")

    assert response.status_code == 204
    assert count(db_session, Assignment) == 0
    assert "Files left after deleting" in caplog.text


@pytest.mark.parametrize(
    ("role", "user_id", "status"),
    [(Role.PROFESSOR, OTHER_PROFESSOR_ID, 404), (Role.STUDENT, STUDENT_ID, 403)],
    ids=["another professor", "a student"],
)
def test_only_the_courses_professor_can_delete_it(
    api: TestClient,
    login_as: LoginAs,
    db_session: Session,
    worked_on: dict[str, Any],
    removed: list[Any],
    role: Role,
    user_id: str,
    status: int,
) -> None:
    login_as(role, user_id)

    response = api.delete(f"/assignments/{worked_on['assignment']['id']}")

    assert response.status_code == status
    assert count(db_session, Assignment) == 1
    assert removed == []


def test_an_unknown_assignment_is_not_found(
    api: TestClient, login_as: LoginAs, removed: list[Any]
) -> None:
    login_as(Role.PROFESSOR, PROFESSOR_ID)

    response = api.delete(f"/assignments/{uuid.uuid4()}")

    assert response.status_code == 404
    assert response.json()["error"]["code"]


# Storage: removing files on Supabase and on this machine


def test_supabase_deletes_the_paths_in_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "supabase_service_role_key", "test-key")
    calls: list[dict[str, Any]] = []

    def request(method: str, url: str, **kwargs: Any) -> httpx.Response:
        calls.append({"method": method, "url": url, **kwargs})
        return httpx.Response(200, request=httpx.Request(method, url))

    monkeypatch.setattr(httpx, "request", request)
    paths = [f"s/q/{n}.png" for n in range(1001)]

    storage.remove("submission-files", paths)

    settings = get_settings()
    assert [call["method"] for call in calls] == ["DELETE", "DELETE"]
    assert calls[0]["url"] == f"{settings.supabase_url}/storage/v1/object/submission-files"
    assert [len(call["json"]["prefixes"]) for call in calls] == [1000, 1]


def test_a_supabase_error_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "supabase_service_role_key", "test-key")
    monkeypatch.setattr(
        httpx,
        "request",
        lambda method, url, **_: httpx.Response(500, request=httpx.Request(method, url)),
    )

    with pytest.raises(storage.StorageError):
        storage.remove("submission-files", ["s/q/a.png"])


def test_local_files_are_removed_and_missing_ones_skipped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(tmp_path))
    monkeypatch.setenv("ENV", "local")
    get_settings.cache_clear()
    try:
        storage.upload("submission-files", "s1/q1/a.png", b"\x89PNG\r\n\x1a\nx", "image/png")

        storage.remove("submission-files", ["s1/q1/a.png", "s1/q1/gone.png"])

        assert not (tmp_path / "submission-files" / "s1/q1/a.png").exists()
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
