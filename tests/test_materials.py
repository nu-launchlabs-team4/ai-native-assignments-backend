import json
import uuid
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx
import pymupdf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.ai.llm import AIUnavailableError, Turn
from app.assignments import pdf_text, storage
from app.assignments.service import MAX_PDF_BYTES
from app.core.constants import MaterialStatus, Role
from app.materials import processing
from app.materials.models import CourseMaterial
from tests.conftest import LoginAs, enroll
from tests.test_assignments import create_course

PROFESSOR_ID = str(uuid.uuid4())
OTHER_PROFESSOR_ID = str(uuid.uuid4())
STUDENT_ID = str(uuid.uuid4())
OTHER_STUDENT_ID = str(uuid.uuid4())


def pdf_bytes(pages: list[str]) -> bytes:
    """A real PDF with one page per string; an empty string makes a page with no text."""
    document = pymupdf.open()
    for text in pages:
        page = document.new_page()
        if text:
            page.insert_text((72, 72), text)
    return document.tobytes()


LECTURE = pdf_bytes(
    [f"Lecture page {number}: the median resists outliers" for number in range(1, 11)]
)


def topics_reply(*topics: dict[str, object]) -> str:
    return json.dumps({"topics": list(topics)})


def topic(title: str, start: int, end: int, practice: int = 2) -> dict[str, object]:
    return {
        "title": title,
        "content": f"## {title}\n\nThe median is the middle value.",
        "page_start": start,
        "page_end": end,
        "practice": [
            {"question": f"Question {index}?", "answer": f"Answer {index}."}
            for index in range(1, practice + 1)
        ],
    }


@dataclass
class RecordingModel:
    """Returns the given replies in order (raising any that are exceptions) and records calls."""

    replies: list[str | Exception]
    calls: list[tuple[str, list[Turn]]] = field(default_factory=list)

    def reply(self, system: str, turns: list[Turn], max_tokens: int) -> str:
        self.calls.append((system, list(turns)))
        reply = self.replies[len(self.calls) - 1]
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def stored() -> dict[str, bytes]:
    """Supabase Storage replaced with a dict, so tests can see and read back what was stored."""
    return {}


@pytest.fixture(autouse=True)
def fake_storage(monkeypatch: pytest.MonkeyPatch, stored: dict[str, bytes]) -> None:
    def upload_pdf(path: str, content: bytes) -> None:
        stored[path] = content

    def download(bucket: str, path: str) -> bytes:
        return stored[path]

    def remove(bucket: str, paths: list[str]) -> None:
        for path in paths:
            stored.pop(path, None)

    def signed_url(bucket: str, path: str, expires_in_seconds: int) -> str:
        return f"https://files.example/{path}?expires={expires_in_seconds}"

    monkeypatch.setattr(storage, "upload_pdf", upload_pdf)
    monkeypatch.setattr(storage, "download", download)
    monkeypatch.setattr(storage, "remove", remove)
    monkeypatch.setattr(storage, "signed_url", signed_url)


@pytest.fixture(autouse=True)
def background_session(monkeypatch: pytest.MonkeyPatch, db_session: Session) -> None:
    # The background reading uses the test database too.
    monkeypatch.setattr(processing, "open_session", lambda: nullcontext(db_session))


def use_model(monkeypatch: pytest.MonkeyPatch, *replies: str | Exception) -> RecordingModel:
    model = RecordingModel(list(replies))
    monkeypatch.setattr(processing, "get_llm", lambda: model)
    return model


def upload(
    api: TestClient, course_id: str, content: bytes = LECTURE, name: str = "week-4_median.pdf"
) -> httpx.Response:
    return api.post(
        f"/courses/{course_id}/materials", files={"file": (name, content, "application/pdf")}
    )


def professors_course(api: TestClient, login_as: LoginAs) -> str:
    login_as(Role.PROFESSOR, PROFESSOR_ID)
    return create_course(api)


def ready_material(api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch) -> dict:
    """A course with one material read into two topics (10 pages: two chunks of up to 8)."""
    course_id = professors_course(api, login_as)
    use_model(
        monkeypatch,
        topics_reply(topic("Mean and median", 1, 4), topic("Outliers", 5, 8)),
        topics_reply(topic("Choosing a measure", 9, 10)),
    )
    material = upload(api, course_id).json()
    return {"course_id": course_id, **api.get(f"/materials/{material['id']}").json()}


# Uploading and reading


def test_upload_reads_the_pdf_into_topics_in_the_background(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch, stored: dict[str, bytes]
) -> None:
    course_id = professors_course(api, login_as)
    model = use_model(
        monkeypatch,
        topics_reply(topic("Mean and median", 1, 4), topic("Outliers", 5, 8)),
        topics_reply(topic("Choosing a measure", 9, 10)),
    )

    response = upload(api, course_id)

    assert response.status_code == 202
    accepted = response.json()
    assert accepted["status"] == MaterialStatus.PROCESSING
    assert accepted["title"] == "week 4 median"
    assert accepted["pages_total"] == 10
    assert list(stored) == [f"materials/{accepted['id']}/{list(stored)[0].split('/')[-1]}"]

    material = api.get(f"/materials/{accepted['id']}").json()
    assert material["status"] == MaterialStatus.READY
    assert material["pages_done"] == 10
    assert material["error"] is None
    assert [item["title"] for item in material["topics"]] == [
        "Mean and median",
        "Outliers",
        "Choosing a measure",
    ]
    assert [item["position"] for item in material["topics"]] == [1, 2, 3]
    assert material["topics"][2]["page_start"] == 9
    assert len(material["topics"][0]["practice"]) == 2
    # One model call per chunk of up to 8 pages, each seeing only its own pages.
    assert len(model.calls) == 2
    assert "--- Page 8 ---" in model.calls[0][0] and "--- Page 9 ---" not in model.calls[0][0]
    assert "--- Page 9 ---" in model.calls[1][0]


def test_upload_needs_the_courses_professor(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch
) -> None:
    course_id = professors_course(api, login_as)
    use_model(monkeypatch)

    login_as(Role.PROFESSOR, OTHER_PROFESSOR_ID)
    assert upload(api, course_id).status_code == 404
    login_as(Role.STUDENT, STUDENT_ID)
    assert upload(api, course_id).status_code == 403


def test_upload_needs_a_session(client: TestClient) -> None:
    assert upload(client, str(uuid.uuid4())).status_code == 401


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (b"not a pdf at all", 415),
        (b"%PDF-1.7\n".ljust(MAX_PDF_BYTES + 1, b"0"), 413),
        (b"%PDF-1.7\nbroken body", 422),
        (pdf_bytes(["", ""]), 422),
    ],
)
def test_bad_pdfs_are_refused_at_once(
    api: TestClient,
    login_as: LoginAs,
    monkeypatch: pytest.MonkeyPatch,
    stored: dict[str, bytes],
    content: bytes,
    expected: int,
) -> None:
    course_id = professors_course(api, login_as)
    model = use_model(monkeypatch)

    response = upload(api, course_id, content)

    assert response.status_code == expected
    assert stored == {}
    assert model.calls == []


def test_a_scanned_pdf_says_why(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch
) -> None:
    course_id = professors_course(api, login_as)
    use_model(monkeypatch)

    response = upload(api, course_id, pdf_bytes(["", ""]))

    assert response.json()["error"]["message"] == processing.NO_TEXT


def test_storage_failure_is_a_502(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch
) -> None:
    course_id = professors_course(api, login_as)
    use_model(monkeypatch)

    def broken(path: str, content: bytes) -> None:
        raise storage.StorageError("down")

    monkeypatch.setattr(storage, "upload_pdf", broken)

    assert upload(api, course_id).status_code == 502


def test_an_unavailable_model_fails_the_material_and_try_again_reads_it(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch
) -> None:
    course_id = professors_course(api, login_as)
    use_model(monkeypatch, AIUnavailableError("down"))

    material_id = upload(api, course_id).json()["id"]

    failed = api.get(f"/materials/{material_id}").json()
    assert failed["status"] == MaterialStatus.FAILED
    assert failed["error"] == processing.AI_UNAVAILABLE

    use_model(
        monkeypatch,
        topics_reply(topic("Mean and median", 1, 8)),
        topics_reply(topic("Choosing a measure", 9, 10)),
    )
    retried = api.post(f"/materials/{material_id}/retry")

    assert retried.status_code == 202
    assert retried.json()["status"] == MaterialStatus.PROCESSING
    ready = api.get(f"/materials/{material_id}").json()
    assert ready["status"] == MaterialStatus.READY
    assert len(ready["topics"]) == 2


def test_an_unreadable_reply_is_tried_again_then_fails(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch
) -> None:
    course_id = professors_course(api, login_as)
    model = use_model(monkeypatch, "not json", "still not json")

    material_id = upload(api, course_id, pdf_bytes(["One page about the median"])).json()["id"]

    material = api.get(f"/materials/{material_id}").json()
    assert material["status"] == MaterialStatus.FAILED
    assert material["error"] == processing.NOT_READ
    assert len(model.calls) == 2


def test_only_a_failed_material_can_be_tried_again(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch
) -> None:
    material = ready_material(api, login_as, monkeypatch)

    assert api.post(f"/materials/{material['id']}/retry").status_code == 409


def test_a_run_cut_off_by_a_restart_reads_as_failed(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch, db_session: Session
) -> None:
    course_id = professors_course(api, login_as)
    # A run that never finished: the background job didn't run, and it started an hour ago.
    monkeypatch.setattr(processing, "process_later", lambda *args: None)
    monkeypatch.setattr("app.materials.router.process_later", lambda *args: None)
    material_id = upload(api, course_id).json()["id"]
    material = db_session.get(CourseMaterial, uuid.UUID(material_id))
    assert material is not None
    material.processing_started_at = datetime.now(UTC) - timedelta(hours=1)
    db_session.commit()

    stale = api.get(f"/materials/{material_id}").json()

    assert stale["status"] == MaterialStatus.FAILED
    assert "stopped before it finished" in stale["error"]


# Reviewing, publishing, deleting


def test_professor_edits_the_title_and_topics(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch
) -> None:
    material = ready_material(api, login_as, monkeypatch)
    body = {
        "title": "Week 4: Mean vs median",
        "topics": [
            {
                "title": "Outliers first",
                "content": "Rewritten.",
                "page_start": 5,
                "page_end": 8,
                "practice": [{"question": "Why?", "answer": "Because."}],
            },
            {"title": "Mean and median", "content": "Kept.", "practice": []},
        ],
    }

    response = api.patch(f"/materials/{material['id']}", json=body)

    assert response.status_code == 200
    saved = response.json()
    assert saved["title"] == "Week 4: Mean vs median"
    assert [(item["position"], item["title"]) for item in saved["topics"]] == [
        (1, "Outliers first"),
        (2, "Mean and median"),
    ]
    assert saved["topics"][0]["practice"] == [{"question": "Why?", "answer": "Because."}]


@pytest.mark.parametrize(
    "body",
    [
        {"title": "No topics", "topics": []},
        {"title": "", "topics": [{"title": "A", "content": "B"}]},
        {
            "title": "Too many practice questions",
            "topics": [
                {
                    "title": "A",
                    "content": "B",
                    "practice": [{"question": "Q", "answer": "A"}] * 4,
                }
            ],
        },
    ],
)
def test_invalid_edits_are_refused(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch, body: dict
) -> None:
    material = ready_material(api, login_as, monkeypatch)

    assert api.patch(f"/materials/{material['id']}", json=body).status_code == 422


def test_a_material_that_isnt_ready_cant_be_edited_or_published(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch
) -> None:
    course_id = professors_course(api, login_as)
    use_model(monkeypatch, AIUnavailableError("down"))
    material_id = upload(api, course_id).json()["id"]
    body = {"title": "T", "topics": [{"title": "A", "content": "B"}]}

    assert api.patch(f"/materials/{material_id}", json=body).status_code == 409
    assert api.post(f"/materials/{material_id}/publish").status_code == 409


def test_only_the_professor_reviews(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch
) -> None:
    material = ready_material(api, login_as, monkeypatch)
    body = {"title": "T", "topics": [{"title": "A", "content": "B"}]}

    login_as(Role.PROFESSOR, OTHER_PROFESSOR_ID)
    assert api.get(f"/materials/{material['id']}").status_code == 404
    assert api.patch(f"/materials/{material['id']}", json=body).status_code == 404
    assert api.post(f"/materials/{material['id']}/publish").status_code == 404
    assert api.delete(f"/materials/{material['id']}").status_code == 404
    login_as(Role.STUDENT, STUDENT_ID)
    assert api.patch(f"/materials/{material['id']}", json=body).status_code == 403
    assert api.post(f"/materials/{material['id']}/publish").status_code == 403


def test_students_see_only_published_materials_of_their_courses(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch, db_session: Session
) -> None:
    material = ready_material(api, login_as, monkeypatch)
    course_id = material["course_id"]
    enroll(db_session, course_id, STUDENT_ID)

    login_as(Role.STUDENT, STUDENT_ID)
    assert api.get(f"/courses/{course_id}/materials").json() == []
    assert api.get(f"/materials/{material['id']}").status_code == 404

    login_as(Role.PROFESSOR, PROFESSOR_ID)
    published = api.post(f"/materials/{material['id']}/publish")
    assert published.status_code == 200
    assert published.json()["published_at"] is not None

    login_as(Role.STUDENT, STUDENT_ID)
    listed = api.get(f"/courses/{course_id}/materials").json()
    assert [(item["title"], item["topic_count"]) for item in listed] == [("week 4 median", 3)]
    assert len(api.get(f"/materials/{material['id']}").json()["topics"]) == 3

    login_as(Role.STUDENT, OTHER_STUDENT_ID)
    assert api.get(f"/courses/{course_id}/materials").status_code == 404
    assert api.get(f"/materials/{material['id']}").status_code == 404


def test_professor_lists_drafts_too(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch
) -> None:
    material = ready_material(api, login_as, monkeypatch)

    listed = api.get(f"/courses/{material['course_id']}/materials").json()

    assert [(item["id"], item["status"], item["published_at"]) for item in listed] == [
        (material["id"], MaterialStatus.READY, None)
    ]


def test_delete_removes_the_material_and_its_pdf(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch, stored: dict[str, bytes]
) -> None:
    material = ready_material(api, login_as, monkeypatch)
    assert stored

    assert api.delete(f"/materials/{material['id']}").status_code == 204

    assert stored == {}
    assert api.get(f"/materials/{material['id']}").status_code == 404


def test_pdf_link_for_the_professor_and_enrolled_students(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch, db_session: Session
) -> None:
    material = ready_material(api, login_as, monkeypatch)
    api.post(f"/materials/{material['id']}/publish")
    enroll(db_session, material["course_id"], STUDENT_ID)

    professor_link = api.get(f"/materials/{material['id']}/pdf-link")
    login_as(Role.STUDENT, STUDENT_ID)
    student_link = api.get(f"/materials/{material['id']}/pdf-link")
    login_as(Role.STUDENT, OTHER_STUDENT_ID)
    outsider = api.get(f"/materials/{material['id']}/pdf-link")

    assert professor_link.status_code == 200
    assert professor_link.json()["url"].startswith(
        f"https://files.example/materials/{material['id']}/"
    )
    assert student_link.status_code == 200
    assert outsider.status_code == 404


def test_student_courses_count_published_materials(
    api: TestClient, login_as: LoginAs, monkeypatch: pytest.MonkeyPatch, db_session: Session
) -> None:
    material = ready_material(api, login_as, monkeypatch)
    enroll(db_session, material["course_id"], STUDENT_ID)

    login_as(Role.STUDENT, STUDENT_ID)
    before = api.get("/student/courses").json()
    login_as(Role.PROFESSOR, PROFESSOR_ID)
    api.post(f"/materials/{material['id']}/publish")
    login_as(Role.STUDENT, STUDENT_ID)
    after = api.get("/student/courses").json()

    assert [(course["id"], course["material_count"]) for course in before] == [
        (material["course_id"], 0)
    ]
    assert after[0]["material_count"] == 1
    login_as(Role.PROFESSOR, PROFESSOR_ID)
    assert api.get("/student/courses").status_code == 403


# Reading the model's reply


def test_parse_topics_makes_the_reply_safe() -> None:
    reply = "Here you go:\n" + topics_reply(
        {"title": "", "content": "Body", "page_start": 3, "page_end": 2, "practice": []},
        {"title": "Empty", "content": "   ", "page_start": 1},
        {
            "title": "Too many questions",
            "content": "Body",
            "page_start": 99,
            "practice": [{"question": f"Q{index}", "answer": "A"} for index in range(5)]
            + [{"question": "No answer", "answer": ""}],
        },
    )

    topics = processing.parse_topics(reply, first_page=1, last_page=8)

    assert topics is not None
    assert [item.title for item in topics] == ["Pages 2–3", "Too many questions"]
    assert (topics[0].page_start, topics[0].page_end) == (2, 3)
    assert topics[1].page_start is None
    assert len(topics[1].practice) == 3


def test_parse_topics_refuses_a_reply_without_json() -> None:
    assert processing.parse_topics("Sorry, I can't.", 1, 8) is None


def test_chunks_cover_every_page_once() -> None:
    assert processing.chunks(17, 8) == [(0, 8), (8, 16), (16, 17)]
    assert processing.chunks(0, 8) == []


def test_extract_pages_keeps_page_numbers_for_blank_pages() -> None:
    pages = pdf_text.extract_pages(pdf_bytes(["First", "", "Third"]), max_pages=10)

    assert pages == ["First", "", "Third"]
    assert pdf_text.extract_pages(pdf_bytes(["A", "B", "C"]), max_pages=2) == ["A", "B"]
