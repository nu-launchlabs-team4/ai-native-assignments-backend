import json
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.ai import service as ai_service
from app.core.constants import MAX_PROJECT_FILE_CHARS_FOR_AI, MAX_PROJECT_FILES, Role
from app.submissions.answers import numbered
from tests.conftest import LoginAs, enroll

PROFESSOR_ID = str(uuid.uuid4())
STUDENT_ID = str(uuid.uuid4())

INTERFACE = (
    "package jsontree;\n\npublic abstract class JsonNode {\n"
    "  public abstract String prettyPrint();\n}\n"
)
STARTERS = [
    {"path": "jsontree/JsonNode.java", "content": INTERFACE, "read_only": True},
    {"path": "jsontree/JsonString.java", "content": "package jsontree;\n", "read_only": False},
]
STRING_CLASS = (
    "package jsontree;\n\npublic class JsonString extends JsonNode {\n"
    '  public String prettyPrint() { return "\\"x\\""; }\n}\n'
)

Json = dict[str, Any]


def project_question(**overrides: Any) -> Json:
    return {
        "prompt": "Implement the jsontree package.",
        "answer_type": "code_project",
        "language": "java",
        "starter_files": STARTERS,
        **overrides,
    }


def create(api: TestClient, login_as: LoginAs, questions: list[Json]) -> Any:
    login_as(Role.PROFESSOR, PROFESSOR_ID)
    course = api.post("/courses", json={"title": "Program Design"}).json()
    return course, api.post(
        "/assignments",
        json={"course_id": course["id"], "title": "A3: JSON tree", "questions": questions},
    )


def start(api: TestClient, login_as: LoginAs, db_session: Session) -> Json:
    course, response = create(api, login_as, [project_question()])
    assignment = response.json()
    api.post(f"/assignments/{assignment['id']}/publish")
    enroll(db_session, course["id"], STUDENT_ID)
    login_as(Role.STUDENT, STUDENT_ID)
    return api.post("/submissions", json={"assignment_id": assignment["id"]}).json()


def save(api: TestClient, submission: Json, files: dict[str, str]) -> Any:
    question_id = submission["assignment"]["questions"][0]["id"]
    return api.put(
        f"/submissions/{submission['id']}/attempt/answers",
        json={"answers": {question_id: json.dumps(files)}},
    )


def starter_files() -> dict[str, str]:
    return {file["path"]: file["content"] for file in STARTERS}


# Questions


def test_professor_creates_a_code_project_with_starter_files(
    api: TestClient, login_as: LoginAs
) -> None:
    _, response = create(api, login_as, [project_question()])

    assert response.status_code == 201
    question = response.json()["questions"][0]
    assert question["answer_type"] == "code_project"
    assert question["language"] == "java"
    assert question["starter_files"] == STARTERS


@pytest.mark.parametrize(
    "question",
    [
        project_question(language=None),
        project_question(starter_files=[{"path": "../secret.java", "content": ""}]),
        project_question(starter_files=[{"path": "/etc/passwd", "content": ""}]),
        project_question(starter_files=[{"path": ".hidden", "content": ""}]),
        project_question(starter_files=[{"path": "a b.java", "content": ""}]),
        project_question(starter_files=[STARTERS[0], STARTERS[0]]),
        {"prompt": "Explain.", "answer_type": "text", "starter_files": STARTERS},
    ],
    ids=["no-language", "climbs-out", "absolute", "hidden", "space", "same-path", "on-text"],
)
def test_bad_code_project_questions_are_refused(
    api: TestClient, login_as: LoginAs, question: Json
) -> None:
    _, response = create(api, login_as, [question])

    assert response.status_code == 422


# Answers


def test_student_adds_and_edits_files(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    submission = start(api, login_as, db_session)
    files = {
        **starter_files(),
        "jsontree/JsonString.java": STRING_CLASS,
        "test/JsonStringTest.java": "class JsonStringTest {}\n",
    }

    response = save(api, submission, files)

    assert response.status_code == 200
    question_id = submission["assignment"]["questions"][0]["id"]
    assert json.loads(response.json()["attempt_answers"][question_id]) == files


@pytest.mark.parametrize(
    ("files", "message"),
    [
        ({**starter_files(), "../x.java": ""}, "letters, digits"),
        ({**starter_files(), "src//Main.java": ""}, "letters, digits"),
        (
            {**starter_files(), **{f"F{i}.java": "" for i in range(MAX_PROJECT_FILES)}},
            "at most",
        ),
        ({**starter_files(), "jsontree/JsonNode.java": "// mine now"}, "can't be changed"),
        ({"jsontree/JsonString.java": STRING_CLASS}, "can't be changed"),
    ],
    ids=["climbs-out", "empty-folder", "too-many", "read-only-edited", "read-only-removed"],
)
def test_bad_project_answers_are_refused(
    api: TestClient, login_as: LoginAs, db_session: Session, files: dict[str, str], message: str
) -> None:
    submission = start(api, login_as, db_session)

    response = save(api, submission, files)

    assert response.status_code == 422
    assert message in response.json()["error"]["message"]


def test_untouched_starter_files_dont_count_as_an_answer(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    submission = start(api, login_as, db_session)
    finish = {"confidence": 3, "approach_note": "One class per node type."}
    save(api, submission, starter_files())

    untouched = api.post(f"/submissions/{submission['id']}/attempt", json=finish)
    save(api, submission, {**starter_files(), "jsontree/JsonString.java": STRING_CLASS})
    changed = api.post(f"/submissions/{submission['id']}/attempt", json=finish)

    assert untouched.status_code == 422
    assert changed.status_code == 200


def test_a_large_project_fits_in_one_answer(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    submission = start(api, login_as, db_session)
    big = {**starter_files(), **{f"jsontree/Gen{i}.java": "x" * 9_000 for i in range(10)}}

    assert save(api, submission, big).status_code == 200


def test_the_tutor_reads_every_file_and_knows_which_are_provided(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    submission = start(api, login_as, db_session)
    long_file = "// " + "y" * (MAX_PROJECT_FILE_CHARS_FOR_AI + 100)
    save(
        api,
        submission,
        {**starter_files(), "jsontree/JsonString.java": STRING_CLASS, "notes.txt": long_file},
    )
    api.post(
        f"/submissions/{submission['id']}/attempt",
        json={"confidence": 3, "approach_note": "One class per node type."},
    )
    systems: list[str] = []

    class RecordingModel:
        def reply(self, system: str, turns: list[Any], max_tokens: int) -> str:
            systems.append(system)
            return "How does JsonString's equals compare two strings?"

    monkeypatch.setattr(ai_service, "get_llm", lambda: RecordingModel())
    api.post(f"/ai/submissions/{submission['id']}/chat", json={"message": "Is my design OK?"})

    context = systems[0]
    assert "--- jsontree/JsonNode.java (provided by the assignment, read-only) ---" in context
    # Numbered by line, so the tutor can point to "line 4".
    assert "--- jsontree/JsonString.java ---\n" + numbered(STRING_CLASS) in context
    assert "4 |   public String prettyPrint()" in context
    assert "… (cut short)" in context
