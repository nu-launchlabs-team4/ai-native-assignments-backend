"""Tests for reading a handout PDF into a draft assignment (#8)."""

import json
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
import pymupdf
import pytest
from fastapi.testclient import TestClient

from app.ai import pdf_questions
from app.ai.llm import AIUnavailableError
from app.ai.pdf_questions import DueDate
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


# Due date, points, and file or link answers (#80)


def test_the_due_date_points_and_file_or_link_answers_come_from_the_handout(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch, uploaded: dict
) -> None:
    reply = {
        **DETECTED,
        "due": {"year": 2026, "month": 12, "day": 8, "time": "14:59"},
        "points": 5,
        "questions": [
            {"prompt": "Draw the precedence graph.", "answer_type": "file"},
            {
                "prompt": "Deploy your app and share the code.",
                "answer_type": "link",
                "link_labels": ["Deployed app", "Source repository", "deployed APP"],
            },
            {"prompt": "Share your repository.", "answer_type": "link", "link_labels": []},
        ],
    }
    use_model(monkeypatch, [json.dumps(reply)])

    draft = upload(api, course(api, login_as), make_pdf(HANDOUT)).json()

    # 2:59 PM in New York (the default course time zone) is 19:59 UTC in December.
    assert draft["due_at"] == "2026-12-08T19:59:00Z"
    assert draft["points"] == 5
    assert [(q["answer_type"], q["link_labels"]) for q in draft["questions"]] == [
        ("file", None),
        ("link", ["Deployed app", "Source repository"]),
        ("link", ["Link"]),
    ]


def test_a_handout_without_a_due_date_or_points_leaves_them_empty(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch, uploaded: dict
) -> None:
    use_model(monkeypatch, [json.dumps({**DETECTED, "due": None, "points": None})])

    draft = upload(api, course(api, login_as), make_pdf(HANDOUT)).json()

    assert (draft["due_at"], draft["points"]) == (None, None)


NOW = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)
NEW_YORK = "America/New_York"


@pytest.mark.parametrize(
    ("due", "expected"),
    [
        # No year: the next Dec 8, this year.
        (DueDate(month=12, day=8, time="14:59"), "2026-12-08T14:59:00-05:00"),
        # No year, and Oct 1 has passed: next year.
        (DueDate(month=10, day=1, time="09:00"), "2027-10-01T09:00:00-04:00"),
        # No time: the end of that day.
        (DueDate(month=12, day=8), "2026-12-08T23:59:00-05:00"),
        # A time that isn't one is treated as no time.
        (DueDate(month=12, day=8, time="25:99"), "2026-12-08T23:59:00-05:00"),
        (DueDate(month=12, day=8, year=2027), "2027-12-08T23:59:00-05:00"),
    ],
)
def test_due_at_fills_in_the_year_time_and_time_zone(due: DueDate, expected: str) -> None:
    assert pdf_questions.due_at(due, NEW_YORK, NOW) == datetime.fromisoformat(expected)


def test_due_at_is_none_for_a_date_that_doesnt_exist() -> None:
    assert pdf_questions.due_at(DueDate(month=2, day=30), NEW_YORK, NOW) is None
    assert pdf_questions.due_at(None, NEW_YORK, NOW) is None


def test_today_is_the_courses_date_not_utcs() -> None:
    # 2 AM UTC on Dec 1 is still Nov 30 in New York, so Nov 30 hasn't passed there yet.
    late = datetime(2026, 12, 1, 2, 0, tzinfo=UTC)

    assert pdf_questions.due_at(
        DueDate(month=11, day=30), NEW_YORK, late
    ) == datetime.fromisoformat("2026-11-30T23:59:00-05:00")


@pytest.mark.parametrize(("points", "expected"), [(5, 5), (7.5, 8), (-1, None), (10**6, None)])
def test_points_out_of_range_are_dropped(points: float, expected: int | None) -> None:
    detected = pdf_questions.parse_detected(json.dumps({**DETECTED, "points": points}))

    assert detected is not None and detected.points == expected


def test_the_model_is_asked_for_clean_markdown_without_the_logistics(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch, uploaded: dict
) -> None:
    formatted = {
        **DETECTED,
        "instructions": "## Overview\n\nRun two models.\n\n## What you need\n\n- 8 GB of memory",
        "questions": [
            {
                "prompt": '1. Run `curl` 3 times.\n2. Set `"temperature": 0`.',
                "answer_type": "text",
            }
        ],
    }
    model = use_model(monkeypatch, [json.dumps(formatted)])

    draft = upload(api, course(api, login_as), make_pdf(HANDOUT)).json()

    system, _ = model.calls[0]
    assert "How to format instructions and prompts (Markdown)" in system
    assert "only fix the layout" in system
    assert "not the due date, points or how to hand in" in system
    # The formatting is kept as the model wrote it.
    assert draft["instructions"] == formatted["instructions"]
    assert draft["questions"][0]["prompt"] == '1. Run `curl` 3 times.\n2. Set `"temperature": 0`.'
