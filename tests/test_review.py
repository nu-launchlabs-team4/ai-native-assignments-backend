"""Tests for the professor's review: the submissions list, the review and the trail (#13)."""

import json
import uuid
from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.constants import Role
from app.submissions.models import Submission
from app.users.models import User
from tests.test_submissions import (
    OTHER_STUDENT_ID,
    PROFESSOR_ID,
    STUDENT_ID,
    all_answers,
    finish_attempt,
    make_assignment,
    question_ids,
    start,
)

LoginAs = Callable[[Role, str], None]
Json = dict[str, Any]

SUMMARY = {
    "initial_approach": "Loop over the characters and count vowels.",
    "confidence": 3,
    "main_misconception": None,
    "ai_suggestions": [
        {
            "concept": "Edge cases",
            "suggestions": [{"text": "Check the empty string", "judgment": "accepted"}],
        }
    ],
    "revision_change": "Added a check for the empty string.",
    "test_cases": ["count_vowels('') == 0"],
    "interview_synthesis": "Explained the loop and the empty-string check clearly.",
    "ai_declaration": "Used only this app's AI tutor.",
    "review_priority": "routine",
    "priority_reasons": ["Interview answers match the revised code."],
}


def add_user(db_session: Session, user_id: str, email: str, role: Role = Role.STUDENT) -> None:
    db_session.add(User(id=uuid.UUID(user_id), email=email, role=role))
    db_session.commit()


def submitted(api: TestClient, login_as: LoginAs, assignment: Json) -> Json:
    """A submission taken through all five steps, with one tutor exchange."""
    submission = start(api, login_as, assignment)
    sid = submission["id"]
    finish_attempt(api, sid, all_answers(assignment))
    api.post(f"/ai/submissions/{sid}/chat", json={"message": "Is my loop right?"})
    api.post(
        f"/submissions/{sid}/evaluation",
        json={"verdict": "partly_correct", "test_case": "count_vowels('') == 0"},
    )
    api.post(f"/ai/submissions/{sid}/chat", json={"message": "How do I handle ''?"})
    code_id = question_ids(assignment)[0]
    revised = api.put(
        f"/submissions/{sid}/revision/answers",
        json={"answers": {code_id: "def count_vowels(t):\n    return 0 if not t else 1"}},
    )
    assert revised.status_code == 200, revised.text
    reasons = {"reasons": {code_id: "The tutor asked about the empty string."}}
    assert api.post(f"/submissions/{sid}/revision", json=reasons).status_code == 200
    done = api.post(
        f"/submissions/{sid}/explanation",
        json={
            "interview_answers": [{"question": "Why a loop?", "answer": "It reads each char."}],
            "ai_declaration": "Used only this app's AI tutor.",
        },
    )
    assert done.status_code == 200, done.text
    return done.json()


# The submissions list


def test_the_professor_lists_their_assignments_submissions(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    add_user(db_session, STUDENT_ID, "ada@uni.edu")
    add_user(db_session, OTHER_STUDENT_ID, "grace@uni.edu")
    assignment = make_assignment(api, login_as, db_session)
    finished = submitted(api, login_as, assignment)
    login_as(Role.STUDENT, OTHER_STUDENT_ID)
    in_progress = api.post("/submissions", json={"assignment_id": assignment["id"]}).json()

    login_as(Role.PROFESSOR, PROFESSOR_ID)
    response = api.get(f"/assignments/{assignment['id']}/submissions")

    assert response.status_code == 200
    body = response.json()
    assert body["assignment_id"] == assignment["id"]
    assert body["assignment_title"] == "Week 3"
    assert [(s["id"], s["student_name"], s["status"]) for s in body["submissions"]] == [
        (finished["id"], "ada@uni.edu", "submitted"),
        (in_progress["id"], "grace@uni.edu", "in_progress"),
    ]
    assert body["submissions"][0]["submitted_at"] is not None
    # Submitting writes the summary (the fake model's reply isn't JSON, so it's the fallback).
    assert [s["review_priority"] for s in body["submissions"]] == ["worth_reviewing", None]


def test_the_review_priority_comes_from_the_summary(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    assignment = make_assignment(api, login_as, db_session)
    finished = submitted(api, login_as, assignment)
    row = db_session.get(Submission, uuid.UUID(finished["id"]))
    assert row is not None
    row.summary = json.dumps({**SUMMARY, "review_priority": "worth_reviewing"})
    db_session.commit()

    login_as(Role.PROFESSOR, PROFESSOR_ID)
    body = api.get(f"/assignments/{assignment['id']}/submissions").json()

    assert body["submissions"][0]["review_priority"] == "worth_reviewing"


def test_another_professors_assignment_is_not_found(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    assignment = make_assignment(api, login_as, db_session)
    login_as(Role.PROFESSOR, str(uuid.uuid4()))

    response = api.get(f"/assignments/{assignment['id']}/submissions")

    assert response.status_code == 404
    assert response.json()["error"]["message"] == "Assignment not found"


def test_students_cant_list_submissions(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    assignment = make_assignment(api, login_as, db_session)
    login_as(Role.STUDENT, STUDENT_ID)

    assert api.get(f"/assignments/{assignment['id']}/submissions").status_code == 403


# The review


def test_the_review_has_no_summary_until_one_is_written(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    add_user(db_session, STUDENT_ID, "ada@uni.edu")
    assignment = make_assignment(api, login_as, db_session)
    submission = start(api, login_as, assignment)

    login_as(Role.PROFESSOR, PROFESSOR_ID)
    body = api.get(f"/submissions/{submission['id']}/review").json()

    assert body["id"] == submission["id"]
    assert body["assignment_title"] == "Week 3"
    assert body["student_name"] == "ada@uni.edu"
    assert body["status"] == "in_progress"
    assert body["submitted_at"] is None
    assert body["summary"] is None


def test_the_review_shows_the_saved_summary(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    assignment = make_assignment(api, login_as, db_session)
    finished = submitted(api, login_as, assignment)
    row = db_session.get(Submission, uuid.UUID(finished["id"]))
    assert row is not None
    row.summary = json.dumps(SUMMARY)
    db_session.commit()

    login_as(Role.PROFESSOR, PROFESSOR_ID)
    summary = api.get(f"/submissions/{finished['id']}/review").json()["summary"]

    assert summary == SUMMARY


def test_an_unreadable_summary_is_left_out(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    assignment = make_assignment(api, login_as, db_session)
    finished = submitted(api, login_as, assignment)
    row = db_session.get(Submission, uuid.UUID(finished["id"]))
    assert row is not None
    row.summary = "An old plain-text summary"
    db_session.commit()

    login_as(Role.PROFESSOR, PROFESSOR_ID)

    assert api.get(f"/submissions/{finished['id']}/review").json()["summary"] is None


def test_a_student_without_an_account_row_still_has_a_name(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    assignment = make_assignment(api, login_as, db_session)
    submission = start(api, login_as, assignment)

    login_as(Role.PROFESSOR, PROFESSOR_ID)

    assert api.get(f"/submissions/{submission['id']}/review").json()["student_name"] == "Student"


# The trail


def test_the_trail_lists_every_step_in_order(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    assignment = make_assignment(api, login_as, db_session)
    finished = submitted(api, login_as, assignment)

    login_as(Role.PROFESSOR, PROFESSOR_ID)
    body = api.get(f"/submissions/{finished['id']}/trail").json()

    entries = body["entries"]
    assert [(e["kind"], e.get("step"), e.get("role")) for e in entries] == [
        ("attempt", None, None),
        ("chat", "feedback", "student"),
        ("chat", "feedback", "assistant"),
        ("evaluation", None, None),
        ("chat", "revise", "student"),
        ("chat", "revise", "assistant"),
        ("revision", None, None),
        ("interview", None, None),
        ("declaration", None, None),
    ]
    attempt = entries[0]
    assert attempt["confidence"] == 3
    assert [a["question_number"] for a in attempt["answers"]] == [1, 2, 3]
    assert attempt["answers"][0]["answer_type"] == "code"
    assert entries[1]["content"] == "Is my loop right?"
    assert entries[3]["verdict"] == "partly_correct"
    assert entries[3]["test_case"] == "count_vowels('') == 0"
    revision = entries[6]["answers"][0]
    assert revision["before"] == all_answers(assignment)[question_ids(assignment)[0]]
    assert revision["after"].startswith("def count_vowels(t):\n    return 0 if not t")
    assert entries[7] | {"id": "", "created_at": ""} == {
        "id": "",
        "created_at": "",
        "kind": "interview",
        "question": "Why a loop?",
        "answer": "It reads each char.",
    }
    assert entries[8]["text"] == "Used only this app's AI tutor."
    assert len({e["id"] for e in entries}) == len(entries)


def test_a_trail_in_progress_has_only_whats_done(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    assignment = make_assignment(api, login_as, db_session)
    submission = start(api, login_as, assignment)
    finish_attempt(api, submission["id"], all_answers(assignment))

    login_as(Role.PROFESSOR, PROFESSOR_ID)
    entries = api.get(f"/submissions/{submission['id']}/trail").json()["entries"]

    assert [e["kind"] for e in entries] == ["attempt"]


def test_another_professors_submission_is_not_found(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    assignment = make_assignment(api, login_as, db_session)
    submission = start(api, login_as, assignment)
    login_as(Role.PROFESSOR, str(uuid.uuid4()))

    for path in ("review", "trail"):
        response = api.get(f"/submissions/{submission['id']}/{path}")
        assert response.status_code == 404
        assert response.json()["error"]["message"] == "Submission not found"


def test_students_cant_read_the_review_or_trail(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    assignment = make_assignment(api, login_as, db_session)
    submission = start(api, login_as, assignment)

    for path in ("review", "trail"):
        assert api.get(f"/submissions/{submission['id']}/{path}").status_code == 403
