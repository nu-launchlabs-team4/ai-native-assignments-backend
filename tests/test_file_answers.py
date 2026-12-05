import json
import uuid
from typing import Any

import pymupdf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.ai import service as ai_service
from app.assignments import storage
from app.core.constants import MAX_FILES_PER_ANSWER, Role
from app.submissions.files import MAX_FILE_BYTES
from tests.conftest import LoginAs, enroll

PROFESSOR_ID = str(uuid.uuid4())
STUDENT_ID = str(uuid.uuid4())
OTHER_STUDENT_ID = str(uuid.uuid4())
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 64
PDF = b"%PDF-1.7\n%%EOF"

Json = dict[str, Any]


@pytest.fixture
def stored(monkeypatch: pytest.MonkeyPatch) -> dict[str, tuple[bytes, str]]:
    """Replace Supabase Storage with a dict of path to (content, content type)."""
    files: dict[str, tuple[bytes, str]] = {}

    def upload(bucket: str, path: str, content: bytes, content_type: str) -> None:
        files[path] = (content, content_type)

    def signed_url(bucket: str, path: str, expires_in_seconds: int) -> str:
        return f"https://storage.test/{bucket}/{path}?token=t&expires={expires_in_seconds}"

    monkeypatch.setattr(storage, "upload", upload)
    monkeypatch.setattr(storage, "signed_url", signed_url)
    return files


def start(api: TestClient, login_as: LoginAs, db_session: Session) -> Json:
    """A published assignment with a file question and a text question, started by the student."""
    login_as(Role.PROFESSOR, PROFESSOR_ID)
    course = api.post("/courses", json={"title": "Databases"}).json()
    assignment = api.post(
        "/assignments",
        json={
            "course_id": course["id"],
            "title": "HW 10: Concurrency",
            "questions": [
                {"prompt": "Upload your precedence graphs.", "answer_type": "file"},
                {"prompt": "Is schedule 1 conflict-serializable?", "answer_type": "text"},
            ],
        },
    ).json()
    api.post(f"/assignments/{assignment['id']}/publish")
    enroll(db_session, course["id"], STUDENT_ID, OTHER_STUDENT_ID)
    login_as(Role.STUDENT, STUDENT_ID)
    return api.post("/submissions", json={"assignment_id": assignment["id"]}).json()


def question_ids(submission: Json) -> tuple[str, str]:
    file_q, text_q = submission["assignment"]["questions"]
    return file_q["id"], text_q["id"]


def upload(
    api: TestClient,
    submission: Json,
    content: bytes = PNG,
    name: str = "graph.png",
    question_id: str | None = None,
) -> Any:
    return api.post(
        f"/submissions/{submission['id']}/files",
        data={"question_id": question_id or question_ids(submission)[0]},
        files={"file": (name, content, "application/octet-stream")},
    )


def save(api: TestClient, submission: Json, files: list[Json], text: str = "") -> Any:
    file_q, text_q = question_ids(submission)
    answers = {file_q: json.dumps(files), **({text_q: text} if text else {})}
    return api.put(f"/submissions/{submission['id']}/attempt/answers", json={"answers": answers})


def entry(uploaded: Json, caption: str = "") -> Json:
    return {"path": uploaded["path"], "name": uploaded["name"], "caption": caption}


# Uploading


@pytest.mark.parametrize(
    ("content", "content_type"),
    [(PNG, "image/png"), (JPEG, "image/jpeg"), (PDF, "application/pdf")],
    ids=["png", "jpeg", "pdf"],
)
def test_student_uploads_a_file_to_their_question(
    api: TestClient,
    login_as: LoginAs,
    db_session: Session,
    stored: dict,
    content: bytes,
    content_type: str,
) -> None:
    submission = start(api, login_as, db_session)
    file_q, _ = question_ids(submission)

    response = upload(api, submission, content, name="schedule 1.png")

    assert response.status_code == 201
    body = response.json()
    assert body["path"].startswith(f"{submission['id']}/{file_q}/")
    assert body["name"] == "schedule 1.png"
    assert body["content_type"] == content_type
    assert body["size"] == len(content)
    assert stored[body["path"]] == (content, content_type)


def test_the_file_kind_comes_from_its_content_not_its_name(
    api: TestClient, login_as: LoginAs, db_session: Session, stored: dict
) -> None:
    submission = start(api, login_as, db_session)

    response = upload(api, submission, b"<script>alert(1)</script>", name="graph.png")

    assert response.status_code == 415
    assert stored == {}


def test_a_file_over_the_limit_is_refused(
    api: TestClient, login_as: LoginAs, db_session: Session, stored: dict
) -> None:
    submission = start(api, login_as, db_session)

    response = upload(api, submission, PNG.ljust(MAX_FILE_BYTES + 1, b"0"))

    assert response.status_code == 413


def test_only_file_questions_take_files(
    api: TestClient, login_as: LoginAs, db_session: Session, stored: dict
) -> None:
    submission = start(api, login_as, db_session)

    response = upload(api, submission, question_id=question_ids(submission)[1])

    assert response.status_code == 422


def test_another_student_cant_upload_to_my_submission(
    api: TestClient, login_as: LoginAs, db_session: Session, stored: dict
) -> None:
    submission = start(api, login_as, db_session)
    login_as(Role.STUDENT, OTHER_STUDENT_ID)

    assert upload(api, submission).status_code == 404


def test_files_are_attached_only_while_the_answers_are_open(
    api: TestClient, login_as: LoginAs, db_session: Session, stored: dict
) -> None:
    submission = start(api, login_as, db_session)
    save(api, submission, [entry(upload(api, submission).json())], text="Yes, no cycle.")
    api.post(
        f"/submissions/{submission['id']}/attempt",
        json={"confidence": 3, "approach_note": "Drew the graphs."},
    )

    assert upload(api, submission).status_code == 409


# The answer


def test_the_answer_lists_uploaded_files_with_captions(
    api: TestClient, login_as: LoginAs, db_session: Session, stored: dict
) -> None:
    submission = start(api, login_as, db_session)
    uploaded = upload(api, submission).json()

    response = save(api, submission, [entry(uploaded, "Schedule 1: T1 -> T2, no cycle")])

    assert response.status_code == 200
    file_q, _ = question_ids(submission)
    assert (
        json.loads(response.json()["attempt_answers"][file_q])[0]["caption"]
        == "Schedule 1: T1 -> T2, no cycle"
    )


@pytest.mark.parametrize(
    "files",
    [
        [{"path": "{other}/graph.png", "name": "graph.png", "caption": ""}],
        [{"path": "{folder}../../{other}/x.png", "name": "x.png", "caption": ""}],
        [{"path": "{folder}a.png", "name": "a.png"}],
        [{"path": "{folder}a.png", "name": "a.png", "caption": "x" * 301}],
        [{"path": "{folder}a.png", "name": "a.png", "caption": ""}] * (MAX_FILES_PER_ANSWER + 1),
    ],
    ids=["another-submission", "climbs-out", "no-caption-key", "caption-too-long", "too-many"],
)
def test_a_file_answer_must_point_at_this_questions_files(
    api: TestClient, login_as: LoginAs, db_session: Session, stored: dict, files: list[Json]
) -> None:
    submission = start(api, login_as, db_session)
    file_q, _ = question_ids(submission)
    folder = f"{submission['id']}/{file_q}/"
    filled = [{k: v.format(folder=folder, other=uuid.uuid4()) for k, v in f.items()} for f in files]

    response = save(api, submission, filled)

    assert response.status_code == 422


def test_the_attempt_needs_a_file(
    api: TestClient, login_as: LoginAs, db_session: Session, stored: dict
) -> None:
    submission = start(api, login_as, db_session)
    finish = {"confidence": 3, "approach_note": "Drew the graphs."}
    save(api, submission, [], text="Yes, no cycle.")

    without = api.post(f"/submissions/{submission['id']}/attempt", json=finish)
    save(api, submission, [entry(upload(api, submission).json())])
    with_file = api.post(f"/submissions/{submission['id']}/attempt", json=finish)

    assert without.status_code == 422
    assert with_file.status_code == 200


def test_the_tutor_reads_file_names_and_captions(
    api: TestClient,
    login_as: LoginAs,
    db_session: Session,
    stored: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    submission = start(api, login_as, db_session)
    save(
        api,
        submission,
        [entry(upload(api, submission).json(), "T1 -> T2 -> T3, no cycle")],
        text="Yes.",
    )
    api.post(
        f"/submissions/{submission['id']}/attempt",
        json={"confidence": 3, "approach_note": "Drew them."},
    )
    systems: list[str] = []

    class RecordingModel:
        def reply(self, system: str, turns: list[Any], max_tokens: int) -> str:
            systems.append(system)
            return "Which conflicts made you draw T1 -> T2?"

    monkeypatch.setattr(ai_service, "get_llm", lambda: RecordingModel())
    api.post(f"/ai/submissions/{submission['id']}/chat", json={"message": "Is my graph right?"})

    assert "File: graph.png. Student's caption: T1 -> T2 -> T3, no cycle" in systems[0]


def test_the_tutor_reads_the_pages_of_an_uploaded_pdf(
    api: TestClient,
    login_as: LoginAs,
    db_session: Session,
    stored: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document = pymupdf.open()
    for text in ("x = 3", "so y = 9"):
        document.new_page().insert_text((72, 72), text)
    submission = start(api, login_as, db_session)
    uploaded = upload(api, submission, document.tobytes(), "working.pdf").json()
    save(api, submission, [entry(uploaded, "My working")], text="Yes.")
    api.post(
        f"/submissions/{submission['id']}/attempt",
        json={"confidence": 3, "approach_note": "Worked it by hand."},
    )
    # The files come back out of the same stand-in for Storage.
    monkeypatch.setattr(storage, "download", lambda bucket, path: stored[path][0])
    calls: list[tuple[str, list[Any]]] = []

    class RecordingModel:
        def reply(self, system: str, turns: list[Any], max_tokens: int) -> str:
            calls.append((system, turns))
            return "On page 2, where does the 9 come from?"

    monkeypatch.setattr(ai_service, "get_llm", lambda: RecordingModel())
    api.post(f"/ai/submissions/{submission['id']}/chat", json={"message": "Is my working right?"})

    system, turns = calls[0]
    assert len(turns[-1].images) == 2
    assert "1. Question 1, working.pdf, page 1 of 2" in system
    assert "2. Question 1, working.pdf, page 2 of 2" in system


def test_before_the_attempt_the_tutor_gets_no_files(
    api: TestClient,
    login_as: LoginAs,
    db_session: Session,
    stored: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    submission = start(api, login_as, db_session)
    save(api, submission, [entry(upload(api, submission).json())])
    monkeypatch.setattr(storage, "download", lambda bucket, path: stored[path][0])
    turns_seen: list[list[Any]] = []

    class RecordingModel:
        def reply(self, system: str, turns: list[Any], max_tokens: int) -> str:
            turns_seen.append(turns)
            return "It asks you to draw one graph per schedule."

    monkeypatch.setattr(ai_service, "get_llm", lambda: RecordingModel())
    api.post(
        f"/ai/submissions/{submission['id']}/chat", json={"message": "What does question 1 ask?"}
    )

    assert turns_seen and all(not turn.images for turn in turns_seen[0])


# Links to files


def test_the_student_and_their_professor_get_a_short_lived_link(
    api: TestClient, login_as: LoginAs, db_session: Session, stored: dict
) -> None:
    submission = start(api, login_as, db_session)
    path = upload(api, submission).json()["path"]
    url = f"/submissions/{submission['id']}/files/link"

    as_student = api.get(url, params={"path": path})
    login_as(Role.PROFESSOR, PROFESSOR_ID)
    as_professor = api.get(url, params={"path": path})

    for response in (as_student, as_professor):
        assert response.status_code == 200
        assert response.json()["url"].startswith("https://storage.test/submission-files/")
        assert response.json()["expires_in"] == 600


@pytest.mark.parametrize(
    "who",
    [(Role.STUDENT, OTHER_STUDENT_ID), (Role.PROFESSOR, str(uuid.uuid4()))],
    ids=["another-student", "another-professor"],
)
def test_nobody_else_gets_a_link(
    api: TestClient, login_as: LoginAs, db_session: Session, stored: dict, who: tuple[Role, str]
) -> None:
    submission = start(api, login_as, db_session)
    path = upload(api, submission).json()["path"]
    login_as(*who)

    response = api.get(f"/submissions/{submission['id']}/files/link", params={"path": path})

    assert response.status_code == 404


def test_a_link_is_only_for_the_submissions_own_files(
    api: TestClient, login_as: LoginAs, db_session: Session, stored: dict
) -> None:
    submission = start(api, login_as, db_session)

    response = api.get(
        f"/submissions/{submission['id']}/files/link", params={"path": f"{uuid.uuid4()}/q/a.png"}
    )

    assert response.status_code == 404
