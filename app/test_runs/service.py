"""Business logic for test runs. Routes call these functions and stay thin."""

import logging
import uuid

from fastapi import HTTPException, status
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.assignments.models import Assignment, Course, Question
from app.core.constants import (
    MAX_TEST_OUTPUT_CHARS,
    MAX_TEST_RUNS_LISTED,
    TEST_RUN_LANGUAGES,
    TEST_RUN_TIMEOUT_SECONDS,
    AnswerType,
    CaseOutcome,
    RunStatus,
    Step,
    SubmissionStatus,
)
from app.core.security import CurrentUser
from app.sessions import service as sessions
from app.submissions import answers as answer_rules
from app.submissions.models import Submission
from app.test_runs.models import TestRun
from app.test_runs.report import CaseResult, parse_report
from app.test_runs.runner import RunJob, RunnerOutput, RunnerUnavailableError, get_runner
from app.test_runs.schemas import TestRunOut

logger = logging.getLogger(__name__)

HTTP_UNPROCESSABLE = 422
SUBMISSION_NOT_FOUND = "Submission not found"
ALREADY_SUBMITTED = "This submission is already submitted"
TESTS_OFF = "Running tests is off for this assignment"
UNKNOWN_QUESTION = "That question isn't in this assignment"
NOT_RUNNABLE = "Tests run only for Java and Python code project questions"
NO_CODE = "Add some code before running tests"
# The tutor reads this much of a run's output when the code didn't compile.
MAX_OUTPUT_CHARS_FOR_AI = 1_500
MAX_FAILURES_FOR_AI = 5


def run_tests(
    db: Session, student: CurrentUser, submission_id: uuid.UUID, question_id: uuid.UUID
) -> TestRunOut:
    """Run the tests of one code project answer in the sandbox and record the result."""
    submission = _get_owned(db, student, submission_id)
    if submission.status == SubmissionStatus.SUBMITTED:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=ALREADY_SUBMITTED)
    assignment = submission.assignment
    if not assignment.test_runs_enabled:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=TESTS_OFF)
    question = _runnable_question(assignment, question_id)
    files = _project_files(submission, question)
    job = RunJob(language=str(question.language), files=files)
    step = submission.current_step

    try:
        runner = get_runner()
        # A run takes seconds, so the database connection goes back to the pool meanwhile.
        db.commit()
        output = runner.run(job)
    except RunnerUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc

    run = _test_run(submission_id, question_id, step, output)
    db.add(run)
    sessions.record_test_run(
        db,
        submission,
        step,
        question_id,
        {
            "test_run_id": str(run.id),
            "status": run.status.value,
            "passed": run.passed,
            "failed": run.failed,
        },
    )
    db.commit()
    db.refresh(run)
    logger.info("Tests run test_run_id=%s status=%s", run.id, run.status)
    return TestRunOut.model_validate(run)


def list_test_runs(db: Session, user: CurrentUser, submission_id: uuid.UUID) -> list[TestRunOut]:
    """A submission's test runs, newest first, for its student or the course's professor."""
    user_id = uuid.UUID(user.id)
    visible = db.scalar(
        select(Submission.id)
        .join(Assignment, Assignment.id == Submission.assignment_id)
        .join(Course, Course.id == Assignment.course_id)
        .where(
            Submission.id == submission_id,
            or_(Submission.student_id == user_id, Course.professor_id == user_id),
        )
    )
    if visible is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=SUBMISSION_NOT_FOUND)
    runs = db.scalars(
        select(TestRun)
        .where(TestRun.submission_id == submission_id)
        .order_by(TestRun.created_at.desc(), TestRun.id)
        .limit(MAX_TEST_RUNS_LISTED)
    )
    return [TestRunOut.model_validate(run) for run in runs]


def latest_runs(db: Session, submission_id: uuid.UUID) -> dict[uuid.UUID, TestRun]:
    """Each question's most recent run on a submission, for the tutor's context."""
    latest: dict[uuid.UUID, TestRun] = {}
    runs = db.scalars(
        select(TestRun)
        .where(TestRun.submission_id == submission_id)
        .order_by(TestRun.created_at.desc(), TestRun.id)
        .limit(MAX_TEST_RUNS_LISTED)
    )
    for run in runs:
        latest.setdefault(run.question_id, run)
    return latest


def describe_for_tutor(position: int, run: TestRun) -> str:
    """The latest run in words for the tutor: what failed, never a score."""
    heading = f"The student's latest test run on question {position}"
    if run.status == RunStatus.TIMED_OUT:
        return (
            f"{heading} ran out of time (over {TEST_RUN_TIMEOUT_SECONDS} seconds), "
            "perhaps an endless loop."
        )
    if run.status == RunStatus.ERROR:
        return (
            f"{heading} didn't finish: the code didn't compile or the tests crashed. "
            f"Output:\n{run.output[:MAX_OUTPUT_CHARS_FOR_AI]}"
        )
    if run.status == RunStatus.NO_TESTS:
        return f"{heading} found no tests."
    summary = f"{heading}: {run.passed} passed, {run.failed} failed."
    failures = [test for test in run.tests if test.get("outcome") == CaseOutcome.FAILED]
    if not failures:
        return summary
    lines = [
        f"- {test.get('name')}: {test.get('message') or 'no message'}"
        for test in failures[:MAX_FAILURES_FOR_AI]
    ]
    return (
        f"{summary}\nFailing tests:\n" + "\n".join(lines) + "\nIf they ask about a failing "
        "test, help them work out why it fails. Don't write the fix."
    )


def _runnable_question(assignment: Assignment, question_id: uuid.UUID) -> Question:
    question = next((q for q in assignment.questions if q.id == question_id), None)
    if question is None:
        raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=UNKNOWN_QUESTION)
    if (
        question.answer_type != AnswerType.CODE_PROJECT
        or question.language not in TEST_RUN_LANGUAGES
    ):
        raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=NOT_RUNNABLE)
    return question


def _project_files(submission: Submission, question: Question) -> dict[str, str]:
    """The saved project, the revision if there is one, with read-only starter files intact."""
    saved = submission.revision_answers.get(question.id) or submission.attempt_answers.get(
        question.id, ""
    )
    files = answer_rules.parse_project(answer_rules.with_starter_files(question, saved))
    if not any(code.strip() for code in files.values()):
        raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=NO_CODE)
    return files


def _test_run(
    submission_id: uuid.UUID, question_id: uuid.UUID, step: Step, output: RunnerOutput
) -> TestRun:
    cases = parse_report(output.report) if output.report is not None else None
    return TestRun(
        id=uuid.uuid4(),
        submission_id=submission_id,
        question_id=question_id,
        step=step,
        status=_status(output, cases),
        passed=_count(cases, CaseOutcome.PASSED),
        failed=_count(cases, CaseOutcome.FAILED),
        skipped=_count(cases, CaseOutcome.SKIPPED),
        tests=[
            {"name": case.name, "outcome": case.outcome.value, "message": case.message}
            for case in cases or []
        ],
        output=output.output[:MAX_TEST_OUTPUT_CHARS],
        duration_ms=output.duration_ms,
    )


def _status(output: RunnerOutput, cases: list[CaseResult] | None) -> RunStatus:
    if output.timed_out:
        return RunStatus.TIMED_OUT
    if cases is None:
        return RunStatus.ERROR
    if not cases:
        return RunStatus.NO_TESTS
    if any(case.outcome == CaseOutcome.FAILED for case in cases):
        return RunStatus.FAILED
    return RunStatus.PASSED


def _count(cases: list[CaseResult] | None, outcome: CaseOutcome) -> int:
    return sum(1 for case in cases or [] if case.outcome == outcome)


def _get_owned(db: Session, student: CurrentUser, submission_id: uuid.UUID) -> Submission:
    # Another student's submission is a 404, not a 403, so ids can't be probed.
    submission = db.scalar(
        select(Submission).where(
            Submission.id == submission_id, Submission.student_id == uuid.UUID(student.id)
        )
    )
    if submission is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=SUBMISSION_NOT_FOUND)
    return submission
