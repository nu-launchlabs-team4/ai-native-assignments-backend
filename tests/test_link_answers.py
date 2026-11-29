import json
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.ai import service as ai_service
from app.core.constants import Role
from tests.conftest import LoginAs, enroll

PROFESSOR_ID = str(uuid.uuid4())
STUDENT_ID = str(uuid.uuid4())
LABELS = ["Deployed app", "Source repository"]
APP_URL = "https://kambaz-akash.vercel.app"
REPO_URL = "https://github.com/akash/kambaz"

Json = dict[str, Any]


def link_question(**overrides: Any) -> Json:
    return {"prompt": "Submit your Vercel app and repository.", "answer_type": "link", **overrides}


def create_assignment(api: TestClient, login_as: LoginAs, questions: list[Json]) -> Any:
    login_as(Role.PROFESSOR, PROFESSOR_ID)
    course = api.post("/courses", json={"title": "Web Development"}).json()
    return course, api.post(
        "/assignments",
        json={"course_id": course["id"], "title": "A3: Kambaz", "questions": questions},
    )


def start_link_submission(api: TestClient, login_as: LoginAs, db_session: Session) -> Json:
    """A published assignment with one link question and one text question, started."""
    course, response = create_assignment(
        api,
        login_as,
        [
            link_question(link_labels=LABELS),
            {"prompt": "What broke when you deployed?", "answer_type": "text"},
        ],
    )
    assignment = response.json()
    api.post(f"/assignments/{assignment['id']}/publish")
    enroll(db_session, course["id"], STUDENT_ID)
    login_as(Role.STUDENT, STUDENT_ID)
    return api.post("/submissions", json={"assignment_id": assignment["id"]}).json()


def link_answer(**links: str) -> str:
    return json.dumps(links)


def save(api: TestClient, submission: Json, link_content: str, text: str = "") -> Any:
    link_id, text_id = (question["id"] for question in submission["assignment"]["questions"])
    answers = {link_id: link_content, **({text_id: text} if text else {})}
    return api.put(f"/submissions/{submission['id']}/attempt/answers", json={"answers": answers})


# Link questions


def test_professor_creates_a_link_question_with_its_labels(
    api: TestClient, login_as: LoginAs
) -> None:
    _, response = create_assignment(
        api, login_as, [link_question(link_labels=["  Deployed app ", "Source repository"])]
    )

    assert response.status_code == 201
    question = response.json()["questions"][0]
    assert question["answer_type"] == "link"
    assert question["link_labels"] == LABELS


def test_other_questions_have_no_link_labels(api: TestClient, login_as: LoginAs) -> None:
    _, response = create_assignment(api, login_as, [{"prompt": "Explain.", "answer_type": "text"}])

    assert response.json()["questions"][0]["link_labels"] is None


@pytest.mark.parametrize(
    "question",
    [
        link_question(),
        link_question(link_labels=[]),
        link_question(link_labels=["App", "app"]),
        link_question(link_labels=["One", "Two", "Three", "Four", "Five", "Six"]),
        {"prompt": "Explain.", "answer_type": "text", "link_labels": ["App"]},
    ],
    ids=["no-labels", "empty-labels", "duplicate-labels", "too-many", "labels-on-text"],
)
def test_link_labels_are_checked(api: TestClient, login_as: LoginAs, question: Json) -> None:
    _, response = create_assignment(api, login_as, [question])

    assert response.status_code == 422


# Link answers


def test_student_saves_links_one_at_a_time(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    submission = start_link_submission(api, login_as, db_session)

    response = save(
        api, submission, link_answer(**{"Deployed app": APP_URL, "Source repository": ""})
    )

    assert response.status_code == 200
    link_id = submission["assignment"]["questions"][0]["id"]
    assert json.loads(response.json()["attempt_answers"][link_id]) == {
        "Deployed app": APP_URL,
        "Source repository": "",
    }


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (link_answer(**{"Deployed app": "http://kambaz.vercel.app"}), "https://"),
        (link_answer(**{"Deployed app": "kambaz.vercel.app"}), "https://"),
        (link_answer(**{"Deployed app": "https://not a url"}), "https://"),
        (link_answer(**{"Deployed app": "https://localhost"}), "https://"),
        (link_answer(**{"Slides": APP_URL}), "doesn't ask for"),
        ("just text", "object of link label to URL"),
        (json.dumps([APP_URL]), "object of link label to URL"),
    ],
    ids=["http", "no-scheme", "space", "no-domain", "unknown-label", "not-json", "a-list"],
)
def test_bad_links_are_refused(
    api: TestClient, login_as: LoginAs, db_session: Session, content: str, message: str
) -> None:
    submission = start_link_submission(api, login_as, db_session)

    response = save(api, submission, content)

    assert response.status_code == 422
    assert message in response.json()["error"]["message"]


def test_the_attempt_needs_every_link(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    submission = start_link_submission(api, login_as, db_session)
    save(api, submission, link_answer(**{"Deployed app": APP_URL}), text="The build failed.")
    finish = {"confidence": 3, "approach_note": "Deployed with Vercel."}

    missing = api.post(f"/submissions/{submission['id']}/attempt", json=finish)
    save(api, submission, link_answer(**{"Deployed app": APP_URL, "Source repository": REPO_URL}))
    complete = api.post(f"/submissions/{submission['id']}/attempt", json=finish)

    assert missing.status_code == 422
    assert complete.status_code == 200


def test_the_tutor_reads_links_as_text_and_knows_it_cant_open_them(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    submission = start_link_submission(api, login_as, db_session)
    save(
        api,
        submission,
        link_answer(**{"Deployed app": APP_URL, "Source repository": REPO_URL}),
        text="The build failed.",
    )
    api.post(
        f"/submissions/{submission['id']}/attempt",
        json={"confidence": 3, "approach_note": "Deployed with Vercel."},
    )
    systems: list[str] = []

    class RecordingModel:
        def reply(self, system: str, turns: list[Any], max_tokens: int) -> str:
            systems.append(system)
            return "What did you change to fix the build?"

    monkeypatch.setattr(ai_service, "get_llm", lambda: RecordingModel())

    api.post(f"/ai/submissions/{submission['id']}/chat", json={"message": "Is my deploy fine?"})

    context = systems[0]
    assert f"Deployed app: {APP_URL}" in context
    assert f"Source repository: {REPO_URL}" in context
    assert "You can't open them" in context
