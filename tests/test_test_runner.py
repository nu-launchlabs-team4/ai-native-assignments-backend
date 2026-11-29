from typing import Any
from unittest.mock import MagicMock

import pytest
from e2b import AuthenticationException, CommandExitException, FileNotFoundException
from e2b import TimeoutException as SandboxTimeout

from app.core.config import get_settings
from app.core.constants import MAX_TEST_MESSAGE_CHARS, TEST_RUN_TIMEOUT_SECONDS, CaseOutcome
from app.test_runs import runner as runner_module
from app.test_runs.report import parse_report
from app.test_runs.runner import (
    COMMANDS,
    PROJECT_DIR,
    E2BRunner,
    FakeRunner,
    RunJob,
    RunnerUnavailableError,
    get_runner,
)

JOB = RunJob(language="java", files={"jsontree/JsonString.java": "class JsonString {}"})
REPORT = '<testsuite tests="1"><testcase classname="a.BTest" name="works()" /></testsuite>'


def fake_sandbox(monkeypatch: pytest.MonkeyPatch) -> tuple[MagicMock, MagicMock]:
    """Replace the E2B Sandbox class; return it and the sandbox it creates."""
    sandbox = MagicMock()
    sandbox.commands.run.return_value = MagicMock(exit_code=0, stdout="all good", stderr="")
    sandbox.files.read.return_value = REPORT
    sandbox_class = MagicMock()
    sandbox_class.create.return_value = sandbox
    monkeypatch.setattr(runner_module, "Sandbox", sandbox_class)
    return sandbox_class, sandbox


# The E2B runner


def test_each_run_gets_a_fresh_sandbox_without_internet(monkeypatch: pytest.MonkeyPatch) -> None:
    sandbox_class, _ = fake_sandbox(monkeypatch)

    E2BRunner("e2b-key", "test-template").run(JOB)

    kwargs = sandbox_class.create.call_args.kwargs
    assert kwargs["template"] == "test-template"
    assert kwargs["allow_internet_access"] is False
    assert kwargs["api_key"] == "e2b-key"
    assert kwargs["timeout"] > TEST_RUN_TIMEOUT_SECONDS


def test_the_project_is_written_and_the_languages_command_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, sandbox = fake_sandbox(monkeypatch)

    output = E2BRunner("e2b-key", "test-template").run(JOB)

    sandbox.files.write_files.assert_called_once_with(
        [{"path": f"{PROJECT_DIR}/jsontree/JsonString.java", "data": "class JsonString {}"}]
    )
    command, report_path = COMMANDS["java"]
    sandbox.commands.run.assert_called_once_with(
        command, cwd=PROJECT_DIR, timeout=TEST_RUN_TIMEOUT_SECONDS
    )
    sandbox.files.read.assert_called_once_with(report_path)
    sandbox.kill.assert_called_once()
    assert (output.exit_code, output.output, output.report) == (0, "all good", REPORT)
    assert output.timed_out is False


def test_failing_tests_exit_non_zero_and_still_report(monkeypatch: pytest.MonkeyPatch) -> None:
    _, sandbox = fake_sandbox(monkeypatch)
    sandbox.commands.run.side_effect = CommandExitException(
        stdout="1 test failed", stderr="", exit_code=1, error=None
    )

    output = E2BRunner("e2b-key", "test-template").run(JOB)

    assert (output.exit_code, output.output, output.report) == (1, "1 test failed", REPORT)


def test_code_that_doesnt_compile_has_no_report(monkeypatch: pytest.MonkeyPatch) -> None:
    _, sandbox = fake_sandbox(monkeypatch)
    sandbox.commands.run.side_effect = CommandExitException(
        stdout="", stderr="error: ';' expected", exit_code=1, error=None
    )
    sandbox.files.read.side_effect = FileNotFoundException("no such file")

    output = E2BRunner("e2b-key", "test-template").run(JOB)

    assert output.report is None
    assert output.output == "error: ';' expected"


def test_a_run_out_of_time_is_timed_out_and_the_sandbox_killed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, sandbox = fake_sandbox(monkeypatch)
    sandbox.commands.run.side_effect = SandboxTimeout("took too long")

    output = E2BRunner("e2b-key", "test-template").run(JOB)

    assert output.timed_out is True
    assert output.report is None
    sandbox.files.read.assert_not_called()
    sandbox.kill.assert_called_once()


def test_a_sandbox_that_wont_start_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    sandbox_class, _ = fake_sandbox(monkeypatch)
    sandbox_class.create.side_effect = AuthenticationException("bad key")

    with pytest.raises(RunnerUnavailableError, match="temporarily unavailable"):
        E2BRunner("e2b-key", "test-template").run(JOB)


def test_a_sandbox_failure_mid_run_is_unavailable_and_still_killed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, sandbox = fake_sandbox(monkeypatch)
    sandbox.files.write_files.side_effect = runner_module.SandboxException("disk full")

    with pytest.raises(RunnerUnavailableError):
        E2BRunner("e2b-key", "test-template").run(JOB)
    sandbox.kill.assert_called_once()


def test_without_a_key_tests_cant_run() -> None:
    with pytest.raises(RunnerUnavailableError, match="E2B_API_KEY"):
        E2BRunner(None, "test-template")


def test_get_runner_follows_the_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    assert isinstance(get_runner(), FakeRunner)

    monkeypatch.setenv("TEST_RUNNER", "e2b")
    monkeypatch.setenv("E2B_API_KEY", "e2b-key")
    get_settings.cache_clear()
    try:
        assert isinstance(get_runner(), E2BRunner)
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


# The report


def test_junits_report_is_read_test_by_test() -> None:
    report = """<?xml version="1.0" encoding="UTF-8"?>
    <testsuite name="JUnit Jupiter" tests="3">
      <testcase name="prettyPrint()" classname="jsontree.JsonStringTest" />
      <testcase name="equals()" classname="jsontree.JsonStringTest">
        <failure message="expected: &lt;a&gt; but was: &lt;b&gt;">trace</failure>
      </testcase>
      <testcase name="later()" classname="jsontree.JsonStringTest"><skipped /></testcase>
    </testsuite>"""

    cases = parse_report(report)

    assert cases is not None
    assert [(c.name, c.outcome, c.message) for c in cases] == [
        ("JsonStringTest.prettyPrint()", CaseOutcome.PASSED, None),
        ("JsonStringTest.equals()", CaseOutcome.FAILED, "expected: <a> but was: <b>"),
        ("JsonStringTest.later()", CaseOutcome.SKIPPED, None),
    ]


def test_pytests_report_is_read_too() -> None:
    report = """<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite tests="2">
      <testcase classname="tests.test_calc" name="test_zero" />
      <testcase classname="tests.test_calc" name="test_add">
        <error>NameError: name 'add' is not defined
        more lines</error>
      </testcase></testsuite></testsuites>"""

    cases = parse_report(report)

    assert cases is not None
    assert [(c.name, c.outcome, c.message) for c in cases] == [
        ("test_calc.test_zero", CaseOutcome.PASSED, None),
        ("test_calc.test_add", CaseOutcome.FAILED, "NameError: name 'add' is not defined"),
    ]


@pytest.mark.parametrize(
    "report",
    [
        "not xml",
        "<html><body>hello</body></html>",
        '<?xml version="1.0"?><!DOCTYPE t [<!ENTITY a "aaaa">]><testsuite>&a;</testsuite>',
        "<testsuite>" + "x" * 2_000_001 + "</testsuite>",
    ],
)
def test_an_unreadable_report_is_none(report: str) -> None:
    assert parse_report(report) is None


def test_long_failure_messages_are_cut() -> None:
    message = "x" * (MAX_TEST_MESSAGE_CHARS + 50)
    report = f'<testsuite><testcase name="t"><failure message="{message}" /></testcase></testsuite>'

    cases: Any = parse_report(report)

    assert len(cases[0].message) == MAX_TEST_MESSAGE_CHARS
