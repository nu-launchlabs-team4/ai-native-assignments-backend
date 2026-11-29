"""Tests for reading a handout PDF into a draft assignment (#8)."""

import json
import uuid
from typing import Any

import httpx
import pymupdf
import pytest
from fastapi.testclient import TestClient

from app.ai import pdf_questions
from app.ai.llm import AIUnavailableError
from app.assignments import storage
from app.assignments.service import NO_QUESTIONS_FOUND
from app.core.constants import Role
from tests.conftest import LoginAs
from tests.test_ai import RecordingModel
from tests.test_assignments import create_course

PROFESSOR_ID = str(uuid.uuid4())
HANDOUT = [
    "HW 3: Recursion. Due Friday. Submit each answer in the app.",
    "1. Write a recursive function count_down(n) that returns [n, ..., 1].",
    "2. Explain why your function stops.",
    "3. Solve the recurrence T(n) = T(n-1) + 1 with T(0) = 0.",
]
DETECTED = {
    "title": "HW 3: Recursion",
    "instructions": "Due Friday. Submit each answer in the app.",
    "questions": [
        {
            "prompt": "Write a recursive function count_down(n) that returns [n, ..., 1].",
            "answer_type": "code",
            "language": "python",
        },
        {"prompt": "Explain why your function stops.", "answer_type": "text", "language": None},
        {
            "prompt": "Solve the recurrence T(n) = T(n-1) + 1 with T(0) = 0.",
            "answer_type": "math",
            "language": None,
        },
    ],
}


def make_pdf(lines: list[str], **save: Any) -> bytes:
    document = pymupdf.open()
    page = document.new_page()
    for index, line in enumerate(lines):
        page.insert_text((72, 72 + 20 * index), line)
    return document.tobytes(**save)


@pytest.fixture
def uploaded(monkeypatch: pytest.MonkeyPatch) -> dict[str, bytes]:
    """Supabase Storage as a dict, so tests can see what was stored."""
    stored: dict[str, bytes] = {}
    monkeypatch.setattr(storage, "upload_pdf", lambda path, content: stored.update({path: content}))
    return stored


def use_model(monkeypatch: pytest.MonkeyPatch, replies: list[str]) -> RecordingModel:
    model = RecordingModel(replies)
    monkeypatch.setattr(pdf_questions, "get_llm", lambda: model)
    return model


def upload(
    api: TestClient, course_id: str, content: bytes, name: str = "hw3.pdf"
) -> httpx.Response:
    return api.post(
        "/assignments/pdf",
        data={"course_id": course_id},
        files={"file": (name, content, "application/pdf")},
    )


def course(api: TestClient, login_as: LoginAs) -> str:
    login_as(Role.PROFESSOR, PROFESSOR_ID)
    return create_course(api)


def test_a_handout_becomes_a_draft_with_its_questions_in_order(
    api: TestClient,
    login_as: LoginAs,
    monkeypatch: pytest.MonkeyPatch,
    uploaded: dict[str, bytes],
) -> None:
    model = use_model(monkeypatch, [json.dumps(DETECTED)])
    course_id = course(api, login_as)
    pdf = make_pdf(HANDOUT)

    response = upload(api, course_id, pdf)

    assert response.status_code == 201, response.text
    draft = response.json()
    assert draft["course_id"] == course_id
    assert draft["title"] == "HW 3: Recursion"
    assert draft["instructions"] == "Due Friday. Submit each answer in the app."
    assert draft["published_at"] is None
    assert [(q["position"], q["answer_type"], q["language"]) for q in draft["questions"]] == [
        (1, "code", "python"),
        (2, "text", None),
        (3, "math", None),
    ]
    assert draft["questions"][2]["prompt"].startswith("Solve the recurrence")
    # The PDF is stored and recorded on the draft.
    assert list(uploaded) == [draft["source_pdf"]]
    assert uploaded[draft["source_pdf"]] == pdf
    assert draft["source_pdf"].startswith(f"assignments/{draft['id']}/")
    # The model read the handout's text, with the rule never to answer.
    system, _ = model.calls[0]
    assert "2. Explain why your function stops." in system
    assert "Never answer, solve or hint at any question" in system


def test_the_draft_can_be_edited_and_published(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch, uploaded: dict
) -> None:
    use_model(monkeypatch, [json.dumps(DETECTED)])
    draft = upload(api, course(api, login_as), make_pdf(HANDOUT)).json()

    assert api.post(f"/assignments/{draft['id']}/publish").status_code == 200


def test_odd_answer_types_and_languages_are_made_safe(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch, uploaded: dict
) -> None:
    reply = {
        "title": "HW 4",
        "questions": [
            {"prompt": "Draw the graph.", "answer_type": "graph"},
            {"prompt": "Write the query.", "answer_type": "code"},
            {"prompt": "Explain it.", "answer_type": "text", "language": "python"},
            {"prompt": "   ", "answer_type": "text"},
        ],
    }
    use_model(monkeypatch, [f"Sure! Here it is:\n{json.dumps(reply)}"])

    draft = upload(api, course(api, login_as), make_pdf(HANDOUT)).json()

    assert [(q["prompt"], q["answer_type"], q["language"]) for q in draft["questions"]] == [
        ("Draw the graph.", "text", None),
        ("Write the query.", "code", "plaintext"),
        ("Explain it.", "text", None),
    ]


def test_an_unreadable_reply_is_tried_again_then_keeps_the_text_for_the_professor(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch, uploaded: dict
) -> None:
    model = use_model(monkeypatch, ["not json", "still not json"])

    draft = upload(api, course(api, login_as), make_pdf(HANDOUT), "HW_3-recursion.pdf").json()

    assert len(model.calls) == 2
    assert draft["title"] == "HW 3 recursion"
    assert [(q["prompt"], q["answer_type"]) for q in draft["questions"]] == [
        (NO_QUESTIONS_FOUND, "text")
    ]
    assert "2. Explain why your function stops." in draft["instructions"]


def test_a_scanned_pdf_with_no_text_skips_the_model(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch, uploaded: dict
) -> None:
    model = use_model(monkeypatch, [json.dumps(DETECTED)])

    response = upload(api, course(api, login_as), make_pdf([]))

    assert response.status_code == 201
    assert model.calls == []
    assert response.json()["questions"][0]["prompt"] == NO_QUESTIONS_FOUND
    assert response.json()["title"] == "hw3"


def test_an_unavailable_model_is_a_503_and_creates_nothing(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch, uploaded: dict
) -> None:
    class Unavailable:
        def reply(self, system: str, turns: list[Any], max_tokens: int) -> str:
            raise AIUnavailableError("The AI tutor is temporarily unavailable")

    monkeypatch.setattr(pdf_questions, "get_llm", lambda: Unavailable())
    course_id = course(api, login_as)

    response = upload(api, course_id, make_pdf(HANDOUT))

    assert response.status_code == 503
    assert uploaded == {}
    assert api.get("/assignments", params={"course_id": course_id}).json() == []


def test_a_storage_failure_creates_nothing(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_model(monkeypatch, [json.dumps(DETECTED)])

    def failing(path: str, content: bytes) -> None:
        raise storage.StorageError("bucket missing")

    monkeypatch.setattr(storage, "upload_pdf", failing)
    course_id = course(api, login_as)

    assert upload(api, course_id, make_pdf(HANDOUT)).status_code == 502
    assert api.get("/assignments", params={"course_id": course_id}).json() == []


@pytest.mark.parametrize(
    ("content", "status", "message"),
    [
        (b"not a pdf at all", 415, "File must be a PDF"),
        (b"%PDF-1.7\nbroken", 422, "This PDF can't be read. Try saving it again as a PDF"),
        (
            make_pdf(HANDOUT, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o"),
            422,
            "This PDF is password-protected. Remove the password first",
        ),
    ],
)
def test_files_that_cant_be_read_are_refused(
    api: TestClient,
    login_as: LoginAs,
    uploaded: dict,
    content: bytes,
    status: int,
    message: str,
) -> None:
    response = upload(api, course(api, login_as), content)

    assert response.status_code == status
    assert response.json()["error"]["message"] == message


def test_another_professors_course_is_not_found(
    api: TestClient, login_as: LoginAs, uploaded: dict
) -> None:
    course_id = course(api, login_as)
    login_as(Role.PROFESSOR, str(uuid.uuid4()))

    assert upload(api, course_id, make_pdf(HANDOUT)).status_code == 404


def test_students_cant_create_assignments_from_a_pdf(
    api: TestClient, login_as: LoginAs, uploaded: dict
) -> None:
    course_id = course(api, login_as)
    login_as(Role.STUDENT, str(uuid.uuid4()))

    assert upload(api, course_id, make_pdf(HANDOUT)).status_code == 403
