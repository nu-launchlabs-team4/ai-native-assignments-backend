import json
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.ai import service as ai_service
from app.core.constants import MAX_GRAPH_NODES, Role
from tests.conftest import LoginAs, enroll

PROFESSOR_ID = str(uuid.uuid4())
STUDENT_ID = str(uuid.uuid4())

Json = dict[str, Any]


def node(node_id: str, label: str) -> Json:
    return {"id": node_id, "label": label}


def edge(source: str, target: str, label: str = "") -> Json:
    return {"from": source, "to": target, "label": label}


T1, T2, T3 = node("a", "T1"), node("b", "T2"), node("c", "T3")


def graph(nodes: list[Json], edges: list[Json]) -> str:
    return json.dumps({"nodes": nodes, "edges": edges})


def start(api: TestClient, login_as: LoginAs, db_session: Session) -> Json:
    login_as(Role.PROFESSOR, PROFESSOR_ID)
    course = api.post("/courses", json={"title": "Databases"}).json()
    assignment = api.post(
        "/assignments",
        json={
            "course_id": course["id"],
            "title": "HW 10: Concurrency",
            "questions": [
                {"prompt": "Draw the precedence graph for schedule 1.", "answer_type": "graph"},
                {"prompt": "Is schedule 1 conflict-serializable?", "answer_type": "text"},
            ],
        },
    ).json()
    api.post(f"/assignments/{assignment['id']}/publish")
    enroll(db_session, course["id"], STUDENT_ID)
    login_as(Role.STUDENT, STUDENT_ID)
    return api.post("/submissions", json={"assignment_id": assignment["id"]}).json()


def save(api: TestClient, submission: Json, content: str, text: str = "") -> Any:
    graph_q, text_q = (q["id"] for q in submission["assignment"]["questions"])
    answers = {graph_q: content, **({text_q: text} if text else {})}
    return api.put(f"/submissions/{submission['id']}/attempt/answers", json={"answers": answers})


def test_student_saves_a_precedence_graph(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    submission = start(api, login_as, db_session)
    content = graph([T1, T2, T3], [edge("a", "b", "W(A) before R(A)"), edge("b", "c")])

    response = save(api, submission, content)

    assert response.status_code == 200
    graph_q = submission["assignment"]["questions"][0]["id"]
    assert json.loads(response.json()["attempt_answers"][graph_q]) == json.loads(content)


def test_a_graph_may_have_a_cycle(api: TestClient, login_as: LoginAs, db_session: Session) -> None:
    # A cycle is a real answer ("not conflict-serializable", "deadlock"), never an error.
    submission = start(api, login_as, db_session)

    response = save(api, submission, graph([T1, T2], [edge("a", "b"), edge("b", "a")]))

    assert response.status_code == 200


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("not json", "list of nodes and a list of arrows"),
        (json.dumps({"nodes": []}), "list of nodes and a list of arrows"),
        (graph([node("a", " ")], []), "needs a name"),
        (graph([node("a", "T" * 21)], []), "needs a name"),
        (graph([T1, node("b", "t1")], []), "different name"),
        (graph([T1, node("a", "T2")], []), "different name"),
        (graph([T1, T2], [edge("a", "z")]), "two different nodes"),
        (graph([T1], [edge("a", "a")]), "two different nodes"),
        (graph([T1, T2], [edge("a", "b"), edge("a", "b")]), "same arrow twice"),
        (graph([T1, T2], [edge("a", "b", "x" * 41)]), "label can be at most"),
        (
            graph([node(str(i), f"T{i}") for i in range(MAX_GRAPH_NODES + 1)], []),
            "at most",
        ),
    ],
    ids=[
        "not-json",
        "no-edges-key",
        "blank-name",
        "long-name",
        "same-name-any-case",
        "same-id",
        "unknown-node",
        "self-loop",
        "duplicate-arrow",
        "long-arrow-label",
        "too-many-nodes",
    ],
)
def test_bad_graphs_are_refused(
    api: TestClient, login_as: LoginAs, db_session: Session, content: str, message: str
) -> None:
    submission = start(api, login_as, db_session)

    response = save(api, submission, content)

    assert response.status_code == 422
    assert message in response.json()["error"]["message"]


def test_the_attempt_needs_a_node(api: TestClient, login_as: LoginAs, db_session: Session) -> None:
    submission = start(api, login_as, db_session)
    finish = {"confidence": 3, "approach_note": "Drew an arrow per conflict."}
    save(api, submission, graph([], []), text="Yes.")

    empty = api.post(f"/submissions/{submission['id']}/attempt", json=finish)
    save(api, submission, graph([T1, T2], [edge("a", "b")]))
    drawn = api.post(f"/submissions/{submission['id']}/attempt", json=finish)

    assert empty.status_code == 422
    assert drawn.status_code == 200


def test_the_tutor_reads_the_graph_without_being_told_about_cycles(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    submission = start(api, login_as, db_session)
    save(
        api, submission, graph([T1, T2, T3], [edge("a", "b", "W(A)"), edge("b", "a")]), text="Yes."
    )
    api.post(
        f"/submissions/{submission['id']}/attempt",
        json={"confidence": 4, "approach_note": "Drew an arrow per conflict."},
    )
    systems: list[str] = []

    class RecordingModel:
        def reply(self, system: str, turns: list[Any], max_tokens: int) -> str:
            systems.append(system)
            return "Follow the arrows from T1. Where do you end up?"

    monkeypatch.setattr(ai_service, "get_llm", lambda: RecordingModel())
    api.post(f"/ai/submissions/{submission['id']}/chat", json={"message": "Is it serializable?"})

    assert "Graph nodes: T1, T2, T3\nArrows: T1 → T2 (W(A)), T2 → T1" in systems[0]
    assert "cycle" not in systems[0].split("Graph nodes:")[1].split("\n\n")[0]
