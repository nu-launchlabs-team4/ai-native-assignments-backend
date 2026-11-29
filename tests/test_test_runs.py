import json
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.ai import service as ai_service
from app.core.constants import Role
from app.test_runs import service as test_run_service
from app.test_runs.runner import RunJob, RunnerOutput, RunnerUnavailableError
from tests.conftest import LoginAs, enroll

PROFESSOR_ID = str(uuid.uuid4())
OTHER_PROFESSOR_ID = str(uuid.uuid4())
STUDENT_ID = str(uuid.uuid4())
OTHER_STUDENT_ID = str(uuid.uuid4())

COURSE_TEST = "package jsontree;\nclass JsonStringTest {}\n"
STARTERS = [
    {"path": "jsontree/JsonNode.java", "content": "package jsontree;\n", "read_only": True},
    {"path": "test/jsontree/JsonStringTest.java", "content": COURSE_TEST, "read_only": True},
]
STUDENT_CLASS = "package jsontree;\npublic class JsonString extends JsonNode {}\n"

JUNIT_REPORT = """<?xml version="1.0" encoding="UTF-8"?>
<testsuite name="JUnit Jupiter" tests="2" failures="1">
<testcase name="prettyPrintQuotesTheValue()" classname="jsontree.JsonStringTest" />
<testcase name="equalStringsAreEqual()" classname="jsontree.JsonStringTest">
<failure message="expected: &lt;a&gt; but was: &lt;b&gt;">stack trace</failure>
</testcase>
</testsuite>
"""

Json = dict[str, Any]


class StubRunner:
    """Returns one prepared result and remembers the job it was given."""

    def __init__(self, output: RunnerOutput) -> None:
        self.output = output
        self.jobs: list[RunJob] = []

    def run(self, job: RunJob) -> RunnerOutput:
        self.jobs.append(job)
        return self.output


def runner_output(**overrides: Any) -> RunnerOutput:
    values: dict[str, Any] = {
        "exit_code": 1,
        "output": "JsonStringTest > equalStringsAreEqual() FAILED",
        "report": JUNIT_REPORT,
        "timed_out": False,
        "duration_ms": 4200,
    }
    return RunnerOutput(**{**values, **overrides})


def use_runner(monkeypatch: pytest.MonkeyPatch, output: RunnerOutput) -> StubRunner:
    runner = StubRunner(output)
    monkeypatch.setattr(test_run_service, "get_runner", lambda: runner)
    return runner


def project_question(**overrides: Any) -> Json:
    return {
        "prompt": "Implement JsonString.",
        "answer_type": "code_project",
        "language": "java",
        "starter_files": STARTERS,
        **overrides,
    }


def start(
    api: TestClient,
    login_as: LoginAs,
    db_session: Session,
    questions: list[Json] | None = None,
    test_runs_enabled: bool = True,
) -> Json:
    login_as(Role.PROFESSOR, PROFESSOR_ID)
    course = api.post("/courses", json={"title": "Program Design"}).json()
    assignment = api.post(
        "/assignments",
        json={
            "course_id": course["id"],
            "title": "A3: JSON tree",
            "test_runs_enabled": test_runs_enabled,
            "questions": questions or [project_question()],
        },
    ).json()
    api.post(f"/assignments/{assignment['id']}/publish")
    enroll(db_session, course["id"], STUDENT_ID, OTHER_STUDENT_ID)
    login_as(Role.STUDENT, STUDENT_ID)
    return api.post("/submissions", json={"assignment_id": assignment["id"]}).json()


def question_id(submission: Json, index: int = 0) -> str:
    return submission["assignment"]["questions"][index]["id"]


def save(api: TestClient, submission: Json, files: dict[str, str], step: str = "attempt") -> None:
    path = "attempt" if step == "attempt" else "revision"
    response = api.put(
        f"/submissions/{submission['id']}/{path}/answers",
        json={"answers": {question_id(submission): json.dumps(files)}},
    )
    assert response.status_code == 200, response.text


def run(api: TestClient, submission: Json, index: int = 0) -> Any:
    return api.post(
        f"/submissions/{submission['id']}/test-runs",
        json={"question_id": question_id(submission, index)},
    )


def saved_project() -> dict[str, str]:
    files = {file["path"]: file["content"] for file in STARTERS}
    return {**files, "jsontree/JsonString.java": STUDENT_CLASS}


# The professor's switch


def test_running_tests_is_off_unless_the_professor_turns_it_on(
    api: TestClient, login_as: LoginAs
) -> None:
    login_as(Role.PROFESSOR, PROFESSOR_ID)
    course = api.post("/courses", json={"title": "Program Design"}).json()
    body = {"course_id": course["id"], "title": "A3", "questions": [project_question()]}

    off = api.post("/assignments", json=body).json()
    on = api.post("/assignments", json={**body, "test_runs_enabled": True}).json()

    assert off["test_runs_enabled"] is False
    assert on["test_runs_enabled"] is True


def test_a_student_cant_run_tests_when_the_professor_left_them_off(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    submission = start(api, login_as, db_session, test_runs_enabled=False)
    save(api, submission, saved_project())

    response = run(api, submission)

    assert response.status_code == 409
    assert response.json()["error"]["message"] == "Running tests is off for this assignment"


# Running


def test_a_run_reports_each_test_and_the_output(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    submission = start(api, login_as, db_session)
    save(api, submission, saved_project())
    use_runner(monkeypatch, runner_output())

    response = run(api, submission)

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "failed"
    assert (body["passed"], body["failed"], body["skipped"]) == (1, 1, 0)
    assert body["tests"] == [
        {
            "name": "JsonStringTest.prettyPrintQuotesTheValue()",
            "outcome": "passed",
            "message": None,
        },
        {
            "name": "JsonStringTest.equalStringsAreEqual()",
            "outcome": "failed",
            "message": "expected: <a> but was: <b>",
        },
    ]
    assert body["output"] == "JsonStringTest > equalStringsAreEqual() FAILED"
    assert body["step"] == "attempt"
    assert body["duration_ms"] == 4200


def test_the_sandbox_gets_the_saved_project_with_the_course_tests_intact(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    submission = start(api, login_as, db_session)
    save(api, submission, saved_project())
    runner = use_runner(monkeypatch, runner_output())

    run(api, submission)

    assert runner.jobs == [RunJob(language="java", files=saved_project())]


def test_all_tests_passing_is_a_pass(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    submission = start(api, login_as, db_session)
    save(api, submission, saved_project())
    report = JUNIT_REPORT.replace(
        '<failure message="expected: &lt;a&gt; but was: &lt;b&gt;">stack trace</failure>', ""
    )
    use_runner(monkeypatch, runner_output(exit_code=0, report=report))

    body = run(api, submission).json()

    assert body["status"] == "passed"
    assert (body["passed"], body["failed"]) == (2, 0)


def test_code_that_doesnt_compile_is_an_error_with_the_compiler_output(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    submission = start(api, login_as, db_session)
    save(api, submission, saved_project())
    compiler = "JsonString.java:2: error: ';' expected"
    use_runner(monkeypatch, runner_output(report=None, output=compiler))

    body = run(api, submission).json()

    assert body["status"] == "error"
    assert body["tests"] == []
    assert body["output"] == compiler


def test_a_run_with_no_tests_says_so(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    submission = start(api, login_as, db_session)
    save(api, submission, saved_project())
    use_runner(monkeypatch, runner_output(exit_code=0, report='<testsuite tests="0" />'))

    assert run(api, submission).json()["status"] == "no_tests"


def test_a_run_that_runs_out_of_time_is_timed_out(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    submission = start(api, login_as, db_session)
    save(api, submission, saved_project())
    use_runner(monkeypatch, runner_output(exit_code=None, report=None, timed_out=True))

    assert run(api, submission).json()["status"] == "timed_out"


def test_the_fake_runner_passes_one_test_per_test_file(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    submission = start(api, login_as, db_session)
    save(api, submission, saved_project())

    body = run(api, submission).json()

    assert body["status"] == "passed"
    assert [test["name"] for test in body["tests"]] == ["JsonStringTest.runs"]


def test_a_revision_runs_instead_of_the_attempt(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    submission = start(api, login_as, db_session)
    save(api, submission, saved_project())
    api.post(
        f"/submissions/{submission['id']}/attempt", json={"confidence": 3, "approach_note": "x"}
    )
    api.post(
        f"/submissions/{submission['id']}/evaluation",
        json={"verdict": "correct", "test_case": "equals on two strings"},
    )
    revised = {**saved_project(), "jsontree/JsonString.java": STUDENT_CLASS + "// fixed\n"}
    save(api, submission, revised, step="revise")
    runner = use_runner(monkeypatch, runner_output())

    body = run(api, submission).json()

    assert body["step"] == "revise"
    assert runner.jobs[0].files["jsontree/JsonString.java"].endswith("// fixed\n")


# What can't run


def test_only_java_and_python_code_projects_run_tests(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    submission = start(
        api,
        login_as,
        db_session,
        questions=[
            project_question(),
            {"prompt": "Explain equals().", "answer_type": "text"},
            project_question(language="javascript", starter_files=None),
        ],
    )

    for index in (1, 2):
        response = run(api, submission, index)
        assert response.status_code == 422
        assert response.json()["error"]["message"] == (
            "Tests run only for Java and Python code project questions"
        )


def test_a_question_from_another_assignment_is_refused(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    submission = start(api, login_as, db_session)

    response = api.post(
        f"/submissions/{submission['id']}/test-runs", json={"question_id": str(uuid.uuid4())}
    )

    assert response.status_code == 422


def test_a_project_with_only_empty_files_doesnt_run(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    submission = start(
        api,
        login_as,
        db_session,
        questions=[project_question(language="python", starter_files=None)],
    )

    response = run(api, submission)

    assert response.status_code == 422
    assert response.json()["error"]["message"] == "Add some code before running tests"


def test_another_students_submission_is_not_found(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    submission = start(api, login_as, db_session)
    login_as(Role.STUDENT, OTHER_STUDENT_ID)

    assert run(api, submission).status_code == 404


def test_professors_cant_run_a_students_tests(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    submission = start(api, login_as, db_session)
    login_as(Role.PROFESSOR, PROFESSOR_ID)

    assert run(api, submission).status_code == 403


def test_a_submitted_submission_cant_run_tests(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    from app.core.constants import SubmissionStatus
    from app.submissions.models import Submission

    submission = start(api, login_as, db_session)
    save(api, submission, saved_project())
    row = db_session.get(Submission, uuid.UUID(submission["id"]))
    assert row is not None
    row.status = SubmissionStatus.SUBMITTED
    db_session.commit()

    response = run(api, submission)

    assert response.status_code == 409
    assert response.json()["error"]["message"] == "This submission is already submitted"


def test_an_unavailable_sandbox_is_a_503_and_records_nothing(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    submission = start(api, login_as, db_session)
    save(api, submission, saved_project())

    def unavailable() -> None:
        raise RunnerUnavailableError("Running tests isn't set up: set E2B_API_KEY")

    monkeypatch.setattr(test_run_service, "get_runner", unavailable)

    response = run(api, submission)

    assert response.status_code == 503
    assert response.json()["error"]["message"] == "Running tests isn't set up: set E2B_API_KEY"
    assert api.get(f"/submissions/{submission['id']}/test-runs").json() == []


def test_runs_are_rate_limited(api: TestClient, login_as: LoginAs, db_session: Session) -> None:
    submission = start(api, login_as, db_session)
    save(api, submission, saved_project())

    statuses = [run(api, submission).status_code for _ in range(11)]

    assert statuses[:10] == [201] * 10
    assert statuses[10] == 429


# Listing, the trail and the tutor


def test_the_student_and_their_professor_list_runs_newest_first(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    submission = start(api, login_as, db_session)
    save(api, submission, saved_project())
    first = run(api, submission).json()
    use_runner(monkeypatch, runner_output())
    second = run(api, submission).json()
    url = f"/submissions/{submission['id']}/test-runs"

    mine = api.get(url).json()
    login_as(Role.PROFESSOR, PROFESSOR_ID)
    professors = api.get(url).json()

    assert [r["id"] for r in mine] == [second["id"], first["id"]]
    assert professors == mine


def test_others_cant_list_a_submissions_runs(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    submission = start(api, login_as, db_session)
    url = f"/submissions/{submission['id']}/test-runs"

    login_as(Role.STUDENT, OTHER_STUDENT_ID)
    assert api.get(url).status_code == 404
    login_as(Role.PROFESSOR, OTHER_PROFESSOR_ID)
    assert api.get(url).status_code == 404


def test_each_run_is_in_the_professors_trail_as_context(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    submission = start(api, login_as, db_session)
    save(api, submission, saved_project())
    use_runner(monkeypatch, runner_output())
    test_run = run(api, submission).json()

    login_as(Role.PROFESSOR, PROFESSOR_ID)
    sessions = api.get(f"/submissions/{submission['id']}/sessions").json()["sessions"]

    events = [e for s in sessions for e in s["events"] if e["type"] == "test_run"]
    assert len(events) == 1
    assert events[0]["question_id"] == question_id(submission)
    assert events[0]["step"] == "attempt"
    assert events[0]["detail"] == {
        "test_run_id": test_run["id"],
        "status": "failed",
        "passed": 1,
        "failed": 1,
    }


def test_the_browser_cant_send_a_test_run_event(
    api: TestClient, login_as: LoginAs, db_session: Session
) -> None:
    submission = start(api, login_as, db_session)
    session = api.post(f"/submissions/{submission['id']}/sessions").json()

    response = api.post(
        f"/sessions/{session['id']}/events",
        json={
            "events": [
                {"type": "test_run", "step": "attempt", "occurred_at": "2026-11-28T10:00:00Z"}
            ]
        },
    )

    assert response.status_code == 422


def test_the_tutor_sees_the_latest_run_and_its_failing_tests(
    api: TestClient, login_as: LoginAs, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    submission = start(api, login_as, db_session)
    save(api, submission, saved_project())
    run(api, submission)  # The fake runner: an earlier, passing run.
    use_runner(monkeypatch, runner_output())
    run(api, submission)
    api.post(
        f"/submissions/{submission['id']}/attempt", json={"confidence": 3, "approach_note": "x"}
    )
    systems: list[str] = []

    class RecordingModel:
        def reply(self, system: str, turns: list[Any], max_tokens: int) -> str:
            systems.append(system)
            return "What does equals() compare by default?"

    monkeypatch.setattr(ai_service, "get_llm", lambda: RecordingModel())
    api.post(f"/ai/submissions/{submission['id']}/chat", json={"message": "Why does it fail?"})

    context = systems[0]
    assert "latest test run on question 1: 1 passed, 1 failed." in context
    assert "- JsonStringTest.equalStringsAreEqual(): expected: <a> but was: <b>" in context
    assert "Don't write the fix." in context
    assert "JsonStringTest.runs" not in context
