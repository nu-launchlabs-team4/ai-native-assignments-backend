"""Tests for the professor's analytics (#87): attention list, overview and class insights."""

import json
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.ai import misconceptions
from app.ai.llm import AIUnavailableError
from app.ai.models import ChatMessage
from app.assignments.models import Assignment
from app.core.constants import EvaluationVerdict, Role, RunStatus, Step, SubmissionStatus
from app.sessions.models import ActivityEvent, WorkSession
from app.submissions.models import StepEntry, Submission
from app.test_runs.models import TestRun
from app.users.models import User
from tests.test_ai import RecordingModel
from tests.test_submissions import PROFESSOR_ID, make_assignment

LoginAs = Callable[[Role, str], None]
Json = dict[str, Any]
NOW = datetime.now(UTC)
STUDENTS = [str(uuid.uuid4()) for _ in range(7)]


@pytest.fixture(autouse=True)
def fresh_cache() -> None:
    misconceptions._cache.clear()


def summary(priority: str = "routine", misconception: str | None = None, **extra: Any) -> str:
    return json.dumps(
        {
            "initial_approach": "Loop over the text.",
            "confidence": extra.pop("confidence", 3),
            "main_misconception": misconception,
            "ai_suggestions": extra.pop(
                "suggestions",
                [
                    {
                        "concept": "Edge cases",
                        "suggestions": [{"text": "Empty", "judgment": "accepted"}],
                    }
                ],
            ),
            "revision_change": "Added a check.",
            "test_cases": [],
            "interview_synthesis": "Explained it.",
            "ai_declaration": "Used the tutor.",
            "review_priority": priority,
            "priority_reasons": extra.pop("reasons", ["Specific reason."]),
        }
    )


def class_of(api: TestClient, login_as: LoginAs, db_session: Session, **assignment: Any) -> Json:
    """An assignment (code, text and math questions) with all STUDENTS enrolled."""
    created = make_assignment(api, login_as, db_session, enrolled=tuple(STUDENTS))
    if assignment:
        db_session.execute(
            update(Assignment).where(Assignment.id == uuid.UUID(created["id"])).values(**assignment)
        )
        db_session.commit()
    for index, student in enumerate(STUDENTS):
        db_session.merge(User(id=uuid.UUID(student), email=f"s{index}@uni.edu", role=Role.STUDENT))
    db_session.commit()
    login_as(Role.PROFESSOR, PROFESSOR_ID)
    return created


def add_submission(
    db_session: Session, assignment: Json, student: str, **fields: Any
) -> Submission:
    row = Submission(
        assignment_id=uuid.UUID(assignment["id"]), student_id=uuid.UUID(student), **fields
    )
    db_session.add(row)
    db_session.commit()
    return row


def submitted(db_session: Session, assignment: Json, student: str, **fields: Any) -> Submission:
    defaults: dict[str, Any] = {
        "status": SubmissionStatus.SUBMITTED,
        "current_step": Step.EXPLAIN,
        "attempt_submitted_at": NOW - timedelta(hours=2),
        "submitted_at": NOW - timedelta(hours=1),
        "confidence": 3,
        "evaluation_verdict": EvaluationVerdict.CORRECT,
    }
    return add_submission(db_session, assignment, student, **{**defaults, **fields})


# The attention list


def test_attention_lists_what_needs_the_professor_most_urgent_first(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    due = class_of(api, login_as, db_session, due_at=NOW + timedelta(hours=24))
    a = STUDENTS
    submitted(db_session, due, a[0], summary=summary("worth_reviewing", reasons=["Thin answer."]))
    submitted(
        db_session, due, a[1], summary=summary("needs_conversation", reasons=["Contradicts."])
    )
    submitted(db_session, due, a[2], summary=summary("routine"))
    # No summary 10 minutes after submitting: it failed. Just submitted: still being written.
    failed = submitted(db_session, due, a[3], submitted_at=NOW - timedelta(minutes=10))
    submitted(db_session, due, a[4], submitted_at=NOW - timedelta(seconds=30))
    draft = api.post(
        "/assignments",
        json={
            "course_id": due["course_id"],
            "title": "Week 4 draft",
            "questions": [{"prompt": "Explain it.", "answer_type": "text"}],
        },
    ).json()

    items = api.get("/professor/attention").json()["items"]

    assert [(i["kind"], i.get("review_priority")) for i in items] == [
        ("review", "needs_conversation"),
        ("review", "worth_reviewing"),
        ("due_soon", None),
        ("summary_failed", None),
        ("draft", None),
    ]
    assert items[0]["reasons"] == ["Contradicts."]
    assert items[0]["student_name"] == "s1@uni.edu"
    assert items[2] | {"due_at": ""} == {
        "kind": "due_soon",
        "assignment_id": due["id"],
        "assignment_title": "Week 3",
        "course_title": "Intro to Programming",
        "due_at": "",
        "enrolled": 7,
        "not_started": 2,
    }
    assert items[3]["submission_id"] == str(failed.id)
    assert items[4]["assignment_id"] == draft["id"]


def test_attention_is_only_the_professors_own(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    assignment = class_of(api, login_as, db_session)
    submitted(db_session, assignment, STUDENTS[0], summary=summary("needs_conversation"))

    login_as(Role.PROFESSOR, str(uuid.uuid4()))

    assert api.get("/professor/attention").json() == {"items": []}


# The assignment overview


def test_the_overview_counts_progress_priorities_timing_and_time_per_step(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    due_at = NOW - timedelta(hours=1, minutes=30)
    assignment = class_of(api, login_as, db_session, due_at=due_at)
    priorities = ["routine", "routine", "routine", "worth_reviewing", "needs_conversation"]
    rows = [
        submitted(
            db_session,
            assignment,
            student,
            summary=summary(priority),
            # Two in before the due date, three after.
            submitted_at=due_at + timedelta(minutes=-10 if index < 2 else 10),
        )
        for index, (student, priority) in enumerate(zip(STUDENTS, priorities, strict=False))
    ]
    add_submission(
        db_session,
        assignment,
        STUDENTS[5],
        current_step=Step.REVISE,
        attempt_submitted_at=NOW,
    )
    for row in rows:
        session = WorkSession(submission_id=row.id, started_at=NOW - timedelta(minutes=30))
        session.ended_at = NOW
        session.events = [
            ActivityEvent(
                type="tab_leave", step=Step.ATTEMPT, occurred_at=NOW - timedelta(minutes=30)
            ),
            ActivityEvent(
                type="tab_leave", step=Step.REVISE, occurred_at=NOW - timedelta(minutes=10)
            ),
        ]
        db_session.add(session)
    db_session.commit()

    body = api.get(f"/assignments/{assignment['id']}/overview").json()

    assert body["funnel"] == {
        "enrolled": 7,
        "started": 6,
        "attempt_done": 6,
        "revised": 5,
        "submitted": 5,
    }
    assert body["on_step"] == {
        "attempt": 0,
        "feedback": 0,
        "evaluate": 0,
        "revise": 1,
        "explain": 0,
    }
    assert body["review_priority"] == {"routine": 3, "worth_reviewing": 1, "needs_conversation": 1}
    assert body["timing"] == {"on_time": 2, "late": 3}
    assert body["median_seconds_per_step"] == {
        "attempt": 1200,
        "feedback": 0,
        "evaluate": 0,
        "revise": 600,
        "explain": 0,
    }


def test_the_overview_shows_each_question(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    assignment = class_of(api, login_as, db_session)
    code_id, text_id, _ = (uuid.UUID(q["id"]) for q in assignment["questions"])
    for index, student in enumerate(STUDENTS[:5]):
        row = submitted(db_session, assignment, student)
        row.entries = [
            StepEntry(step=Step.ATTEMPT, question_id=text_id, content="first"),
            StepEntry(
                step=Step.REVISE, question_id=text_id, content="changed" if index < 2 else "first"
            ),
        ]
        db_session.add_all(
            [
                TestRun(
                    submission_id=row.id,
                    question_id=code_id,
                    step=Step.ATTEMPT,
                    status=RunStatus.PASSED if index < 4 else RunStatus.FAILED,
                ),
                ChatMessage(
                    submission_id=row.id, role="assistant", content="In Question 2, look again."
                ),
                ChatMessage(submission_id=row.id, role="student", content="What about question 1?"),
            ]
        )
    db_session.add(
        ChatMessage(
            submission_id=row.id, role="assistant", content="Q1 line 3, and Q2 too. Question 12 no."
        )
    )
    db_session.commit()

    questions = api.get(f"/assignments/{assignment['id']}/overview").json()["questions"]

    assert [
        (q["position"], q["test_pass_rate"], q["changed_in_revision"], q["tutor_mentions"])
        for q in questions
    ] == [
        (1, 0.8, None, 1),
        (2, None, 0.4, 6),
        (3, None, None, 0),
    ]


def test_too_few_students_hides_the_aggregates_but_not_the_counts(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    assignment = class_of(api, login_as, db_session, due_at=NOW)
    for student in STUDENTS[:3]:
        submitted(db_session, assignment, student, summary=summary("needs_conversation"))

    body = api.get(f"/assignments/{assignment['id']}/overview").json()
    insights = api.get(f"/assignments/{assignment['id']}/insights").json()

    assert body["funnel"]["submitted"] == 3
    assert (body["review_priority"], body["timing"], body["median_seconds_per_step"]) == (
        None,
        None,
        None,
    )
    assert insights["students"] == 3
    assert (insights["misconceptions"], insights["ai_use"], insights["confidence"]) == (
        None,
        None,
        None,
    )


# Class insights


def grouping_model(monkeypatch: pytest.MonkeyPatch, replies: list[str]) -> RecordingModel:
    model = RecordingModel(replies)
    monkeypatch.setattr(misconceptions, "get_llm", lambda: model)
    return model


def test_insights_group_misconceptions_and_show_how_the_class_used_the_ai(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    assignment = class_of(api, login_as, db_session)
    texts = ["Uppercase vowels don't count", "Thought 'A' isn't a vowel", "Off by one", None, None]
    judgments = ["accepted", "changed", "rejected", "accepted", "accepted"]
    verdicts = list(EvaluationVerdict)[:3] + [EvaluationVerdict.CORRECT] * 2
    rows = []
    for index, student in enumerate(STUDENTS[:5]):
        rows.append(
            submitted(
                db_session,
                assignment,
                student,
                evaluation_verdict=verdicts[index],
                summary=summary(
                    "needs_conversation" if index == 0 else "routine",
                    texts[index],
                    confidence=5 if index == 0 else 3,
                    suggestions=[
                        {
                            "concept": "c",
                            "suggestions": [{"text": "t", "judgment": judgments[index]}],
                        }
                    ],
                ),
            )
        )
    for _ in range(7):
        db_session.add(ChatMessage(submission_id=rows[0].id, role="student", content="Help?"))
    db_session.add(ChatMessage(submission_id=rows[1].id, role="student", content="Hint?"))
    db_session.commit()
    # The model sees the misconceptions in sorted order: 1 "Off by one", 2 "Thought…", 3 "Upper…".
    model = grouping_model(
        monkeypatch,
        [
            json.dumps(
                {"groups": [{"label": "Thought uppercase vowels don't count", "members": [2, 3]}]}
            )
        ],
    )

    body = api.get(f"/assignments/{assignment['id']}/insights").json()

    assert body["scope"] == "assignment"
    assert body["students"] == 5
    assert body["misconceptions"] == [
        {
            "label": "Thought uppercase vowels don't count",
            "count": 2,
            "of": 5,
            "submission_ids": [str(rows[0].id), str(rows[1].id)],
        }
    ]
    assert "Never judge, grade or score students" in model.calls[0][0]
    assert body["ai_use"] == {
        "suggestions": {"accepted": 3, "changed": 1, "rejected": 1},
        "verdicts": {"correct": 3, "partly_correct": 1, "incorrect": 1},
        "messages_per_student": [
            {"label": "0", "students": 3},
            {"label": "1–5", "students": 1},
            {"label": "6–15", "students": 1},
            {"label": "16+", "students": 0},
        ],
    }
    assert body["confidence"][2] == {
        "confidence": 3,
        "priority": {"routine": 4, "worth_reviewing": 0, "needs_conversation": 0},
    }
    assert body["confidence"][4]["priority"]["needs_conversation"] == 1


def test_grouping_is_cached_until_a_new_summary_arrives(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    assignment = class_of(api, login_as, db_session)
    for student in STUDENTS[:5]:
        submitted(db_session, assignment, student, summary=summary("routine", "Same mistake"))
    reply = json.dumps({"groups": [{"label": "Same mistake", "members": [1, 2, 3, 4, 5]}]})
    model = grouping_model(monkeypatch, [reply, reply])
    url = f"/assignments/{assignment['id']}/insights"

    api.get(url)
    api.get(url)
    submitted(db_session, assignment, STUDENTS[5], summary=summary("routine", "Same mistake"))
    api.get(url)

    assert len(model.calls) == 2


def test_without_the_model_identical_misconceptions_are_still_grouped(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    assignment = class_of(api, login_as, db_session)
    for index, student in enumerate(STUDENTS[:5]):
        text = "Off  by ONE" if index < 3 else f"Unique {index}"
        submitted(db_session, assignment, student, summary=summary("routine", text))

    class Unavailable:
        def reply(self, system: str, turns: list[Any], max_tokens: int) -> str:
            raise AIUnavailableError("down")

    monkeypatch.setattr(misconceptions, "get_llm", lambda: Unavailable())

    groups = api.get(f"/assignments/{assignment['id']}/insights").json()["misconceptions"]

    assert [(g["count"], g["of"]) for g in groups] == [(3, 5)]


def test_course_insights_cover_every_assignment(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = class_of(api, login_as, db_session)
    second = api.post(
        "/assignments",
        json={
            "course_id": first["course_id"],
            "title": "Week 4",
            "questions": [{"prompt": "Explain.", "answer_type": "text"}],
        },
    ).json()
    for student in STUDENTS[:3]:
        submitted(db_session, first, student, summary=summary("routine"))
    for student in STUDENTS[:2]:
        submitted(db_session, second, student, summary=summary("worth_reviewing"))
    grouping_model(monkeypatch, [])

    body = api.get(f"/courses/{first['course_id']}/insights").json()

    assert (body["scope"], body["title"], body["students"]) == ("course", "Intro to Programming", 5)
    assert body["confidence"][2]["priority"] == {
        "routine": 3,
        "worth_reviewing": 2,
        "needs_conversation": 0,
    }


# Access


def test_another_professor_gets_not_found_and_students_are_refused(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    assignment = class_of(api, login_as, db_session)
    urls = [
        f"/assignments/{assignment['id']}/overview",
        f"/assignments/{assignment['id']}/insights",
        f"/courses/{assignment['course_id']}/insights",
    ]

    login_as(Role.PROFESSOR, str(uuid.uuid4()))
    assert [api.get(url).status_code for url in urls] == [404, 404, 404]
    login_as(Role.STUDENT, STUDENTS[0])
    assert [api.get(url).status_code for url in [*urls, "/professor/attention"]] == [403] * 4


# Grouping on its own


def test_parse_groups_drops_unknown_and_repeated_numbers() -> None:
    groups_json = [{"label": "A", "members": [1, 2, 9]}, {"label": "B", "members": [2, 3]}]
    reply = "Sure: " + json.dumps({"groups": groups_json})

    groups = misconceptions.parse_groups(reply, 3)

    assert groups == [
        misconceptions.Group(label="A", members=(0, 1)),
        misconceptions.Group(label="B", members=(2,)),
    ]
    assert misconceptions.parse_groups("not json", 3) is None
