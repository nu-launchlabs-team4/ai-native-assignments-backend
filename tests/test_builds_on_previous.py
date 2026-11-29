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

PARSER = {
    "parser/JsonParser.java": "interface JsonParser {}",
    "parser/Validator.java": "class Validator {}",
}
PROVIDED = "interface JsonParser<T> { T output(); }"

Json = dict[str, Any]


def project(starters: list[Json] | None = None) -> Json:
    return {
        "prompt": "Write the parser.",
        "answer_type": "code_project",
        "language": "java",
        **({"starter_files": starters} if starters else {}),
    }


def text(prompt: str = "Explain your design.") -> Json:
    return {"prompt": prompt, "answer_type": "text"}


def course(api: TestClient, login_as: LoginAs) -> Json:
    login_as(Role.PROFESSOR, PROFESSOR_ID)
    return api.post("/courses", json={"title": "Program Design"}).json()


def assignment(
    api: TestClient, course_id: str, title: str, questions: list[Json], **fields: Any
) -> Any:
    return api.post(
        "/assignments",
        json={"course_id": course_id, "title": title, "questions": questions, **fields},
    )


def submit_all(api: TestClient, submission: Json, answers: dict[str, str]) -> None:
    """Hand in every step of a submission, with these answers as the revision."""
    sid = submission["id"]
    api.put(f"/submissions/{sid}/attempt/answers", json={"answers": answers})
    api.post(
        f"/submissions/{sid}/attempt", json={"confidence": 4, "approach_note": "A state machine."}
    )
    api.post(f"/submissions/{sid}/evaluation", json={"verdict": "correct", "test_case": "{}"})
    api.post(f"/submissions/{sid}/revision", json={})
    response = api.post(
        f"/submissions/{sid}/explanation",
        json={
            "interview_answers": [{"question": "Why?", "answer": "Because."}],
            "ai_declaration": "None.",
        },
    )
    assert response.status_code == 200, response.json()


def setup(
    api: TestClient,
    login_as: LoginAs,
    db_session: Session,
    a3_questions: list[Json],
    submit: bool = True,
) -> Json:
    """A2 (a parser project and a written answer), then A3 building on it. Returns A3, started."""
    c = course(api, login_as)
    a2 = assignment(api, c["id"], "A2: JSON parser", [project(), text()]).json()
    a3 = assignment(
        api, c["id"], "A3: JSON tree", a3_questions, previous_assignment_id=a2["id"]
    ).json()
    for a in (a2, a3):
        api.post(f"/assignments/{a['id']}/publish")
    enroll(db_session, c["id"], STUDENT_ID)
    login_as(Role.STUDENT, STUDENT_ID)
    a2_sub = api.post("/submissions", json={"assignment_id": a2["id"]}).json()
    project_q, text_q = (q["id"] for q in a2_sub["assignment"]["questions"])
    if submit:
        submit_all(api, a2_sub, {project_q: json.dumps(PARSER), text_q: "One class per state."})
    return api.post("/submissions", json={"assignment_id": a3["id"]}).json()


# Professors


def test_an_assignment_builds_on_another_in_the_same_course(
    api: TestClient, login_as: LoginAs
) -> None:
    c = course(api, login_as)
    a2 = assignment(api, c["id"], "A2", [text()]).json()

    a3 = assignment(api, c["id"], "A3", [text()], previous_assignment_id=a2["id"])

    assert a3.status_code == 201
    assert a3.json()["previous_assignment_id"] == a2["id"]


def test_it_cant_build_on_another_courses_assignment_or_itself(
    api: TestClient, login_as: LoginAs
) -> None:
    c = course(api, login_as)
    other = api.post("/courses", json={"title": "Databases"}).json()
    elsewhere = assignment(api, other["id"], "HW 10", [text()]).json()
    a3 = assignment(api, c["id"], "A3", [text()]).json()

    from_elsewhere = assignment(
        api, c["id"], "A4", [text()], previous_assignment_id=elsewhere["id"]
    )
    on_itself = api.patch(
        f"/assignments/{a3['id']}",
        json={"title": "A3", "questions": [text()], "previous_assignment_id": a3["id"]},
    )

    assert from_elsewhere.status_code == 422
    assert on_itself.status_code == 422


# Students


def test_starting_copies_the_submitted_answers_into_matching_questions(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    a3 = setup(api, login_as, db_session, [project(), text("Explain how equals() works.")])

    project_q, text_q = (q["id"] for q in a3["assignment"]["questions"])
    assert json.loads(a3["attempt_answers"][project_q]) == PARSER
    assert a3["attempt_answers"][text_q] == "One class per state."
    assert a3["started_from_submission_id"] is not None


def test_provided_files_stay_as_this_assignment_provides_them(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    starters = [{"path": "parser/JsonParser.java", "content": PROVIDED, "read_only": True}]
    a3 = setup(api, login_as, db_session, [project(starters), text()])

    files = json.loads(a3["attempt_answers"][a3["assignment"]["questions"][0]["id"]])
    assert files["parser/JsonParser.java"] == PROVIDED
    assert files["parser/Validator.java"] == "class Validator {}"


def test_a_question_of_another_type_starts_fresh(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    a3 = setup(api, login_as, db_session, [text("Describe the tree."), text()])

    first, second = (q["id"] for q in a3["assignment"]["questions"])
    assert first not in a3["attempt_answers"]
    assert a3["attempt_answers"][second] == "One class per state."


def test_nothing_is_copied_until_the_previous_one_is_submitted(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    a3 = setup(api, login_as, db_session, [project(), text()], submit=False)

    assert a3["attempt_answers"] == {}
    assert a3["started_from_submission_id"] is None


def test_the_tutor_knows_what_the_assignment_builds_on(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    a3 = setup(api, login_as, db_session, [project(), text()])
    api.post(
        f"/submissions/{a3['id']}/attempt", json={"confidence": 3, "approach_note": "Reuse it."}
    )
    systems: list[str] = []

    class RecordingModel:
        def reply(self, system: str, turns: list[Any], max_tokens: int) -> str:
            systems.append(system)
            return "What does your parser return for an empty object?"

    monkeypatch.setattr(ai_service, "get_llm", lambda: RecordingModel())
    api.post(f"/ai/submissions/{a3['id']}/chat", json={"message": "Can I reuse my parser?"})

    assert 'builds on the student\'s earlier assignment "A2: JSON parser"' in systems[0]
