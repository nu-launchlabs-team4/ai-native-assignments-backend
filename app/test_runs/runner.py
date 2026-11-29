"""Where a student's tests run, chosen by the TEST_RUNNER setting.

- e2b:  a hosted E2B sandbox, with E2B_API_KEY. A fresh sandbox per run, internet off, a
        time limit, and memory capped by the template. Student code never runs in the API.
- fake: canned results, one passing test per test file. For tests and working offline.

The service calls get_runner().run(...), so switching runners changes no feature code.
"""

import logging
import re
import time
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Protocol
from xml.sax.saxutils import quoteattr

import httpx
from e2b import (
    AuthenticationException,
    CommandExitException,
    NotFoundException,
    Sandbox,
    SandboxException,
    TimeoutException,
)

from app.core.config import get_settings
from app.core.constants import TEST_RUN_TIMEOUT_SECONDS

logger = logging.getLogger(__name__)

PROJECT_DIR = "/home/user/project"
RUN_DIR = "/tmp/run"
JUNIT_JAR = "/opt/junit/junit.jar"
# The sandbox outlives the command a little, so its report can still be read.
SANDBOX_SECONDS = TEST_RUN_TIMEOUT_SECONDS + 60

# Each language's command, run in PROJECT_DIR, and the JUnit XML report it writes.
# Java: compile every .java file with JUnit on the class path, then run every test class.
# Python: pytest finds test_*.py and *_test.py files.
COMMANDS: dict[str, tuple[str, str]] = {
    "java": (
        f"mkdir -p {RUN_DIR}/classes {RUN_DIR}/reports"
        f" && find . -name '*.java' > {RUN_DIR}/sources.txt"
        f" && javac -J-Xmx512m -encoding UTF-8 -d {RUN_DIR}/classes -cp {JUNIT_JAR}"
        f" @{RUN_DIR}/sources.txt"
        f" && java -Xmx512m -jar {JUNIT_JAR} execute --class-path {RUN_DIR}/classes"
        f" --scan-class-path --reports-dir {RUN_DIR}/reports"
        " --details=tree --disable-ansi-colors --disable-banner",
        f"{RUN_DIR}/reports/TEST-junit-jupiter.xml",
    ),
    "python": (
        f"mkdir -p {RUN_DIR}"
        f" && python3 -m pytest -q -p no:cacheprovider --junitxml={RUN_DIR}/report.xml",
        f"{RUN_DIR}/report.xml",
    ),
}

UNAVAILABLE = "Running tests is temporarily unavailable. Try again in a minute"


class RunnerUnavailableError(Exception):
    """The tests couldn't run. The message is safe to show to the student."""


@dataclass(frozen=True)
class RunJob:
    language: str
    # The project's files by path, as saved: {"jsontree/JsonNode.java": "..."}.
    files: dict[str, str]


@dataclass(frozen=True)
class RunnerOutput:
    # None when the run timed out.
    exit_code: int | None
    # What the compiler and the test runner printed.
    output: str
    # The JUnit XML report, or None when there was none (the code didn't compile).
    report: str | None
    timed_out: bool
    duration_ms: int


class Runner(Protocol):
    def run(self, job: RunJob) -> RunnerOutput:
        """Run the project's tests and return what happened."""
        ...


class E2BRunner:
    """A fresh E2B sandbox for every run, killed afterwards."""

    def __init__(self, api_key: str | None, template: str) -> None:
        if not api_key:
            raise RunnerUnavailableError("Running tests isn't set up: set E2B_API_KEY")
        self._api_key = api_key
        self._template = template

    def run(self, job: RunJob) -> RunnerOutput:
        command, report_path = COMMANDS[job.language]
        started = time.monotonic()
        try:
            sandbox = Sandbox.create(
                template=self._template,
                timeout=SANDBOX_SECONDS,
                allow_internet_access=False,
                api_key=self._api_key,
            )
        except (SandboxException, AuthenticationException, httpx.HTTPError) as exc:
            # The exception type only: its message can echo request details.
            logger.warning("E2B sandbox didn't start: %s", type(exc).__name__)
            raise RunnerUnavailableError(UNAVAILABLE) from exc
        try:
            sandbox.files.write_files(
                [
                    {"path": f"{PROJECT_DIR}/{path}", "data": code}
                    for path, code in job.files.items()
                ]
            )
            exit_code, output, timed_out = _run_command(sandbox, command)
            report = None if timed_out else _read_report(sandbox, report_path)
        except (SandboxException, httpx.HTTPError) as exc:
            logger.warning("E2B test run failed: %s", type(exc).__name__)
            raise RunnerUnavailableError(UNAVAILABLE) from exc
        finally:
            _kill(sandbox)
        return RunnerOutput(
            exit_code=exit_code,
            output=output,
            report=report,
            timed_out=timed_out,
            duration_ms=_ms_since(started),
        )


def _run_command(sandbox: Sandbox, command: str) -> tuple[int | None, str, bool]:
    """The command's exit code and output, and whether it ran out of time."""
    try:
        result = sandbox.commands.run(command, cwd=PROJECT_DIR, timeout=TEST_RUN_TIMEOUT_SECONDS)
    except CommandExitException as exc:
        # Failing tests and compile errors exit non-zero: an answer, not a problem.
        return exc.exit_code, _joined(exc.stdout, exc.stderr), False
    except TimeoutException:
        return None, "", True
    return result.exit_code, _joined(result.stdout, result.stderr), False


def _read_report(sandbox: Sandbox, path: str) -> str | None:
    try:
        return sandbox.files.read(path)
    except NotFoundException:
        return None


def _kill(sandbox: Sandbox) -> None:
    try:
        sandbox.kill()
    except (SandboxException, httpx.HTTPError) as exc:
        # It ends on its own at SANDBOX_SECONDS anyway.
        logger.warning("E2B sandbox wasn't killed: %s", type(exc).__name__)


class FakeRunner:
    """One passing test per test file, so the flow works without a sandbox."""

    TEST_FILE = re.compile(r"(^|/)(test_[^/]*\.py|[^/]*_test\.py|[^/]*Tests?\.java)$")

    def run(self, job: RunJob) -> RunnerOutput:
        test_files = sorted(path for path in job.files if self.TEST_FILE.search(path))
        cases = "".join(
            f"<testcase classname={quoteattr(PurePosixPath(path).stem)} name={quoteattr('runs')} />"
            for path in test_files
        )
        report = f'<testsuite name="fake" tests="{len(test_files)}">{cases}</testsuite>'
        return RunnerOutput(
            exit_code=0,
            output=f"{len(test_files)} test file(s) run by the fake runner",
            report=report,
            timed_out=False,
            duration_ms=0,
        )


def get_runner() -> Runner:
    """The test runner picked by TEST_RUNNER. Raises RunnerUnavailableError if it can't run."""
    settings = get_settings()
    if settings.test_runner == "fake":
        return FakeRunner()
    return E2BRunner(settings.e2b_api_key, settings.e2b_template)


def _joined(stdout: str, stderr: str) -> str:
    return "\n".join(part for part in (stdout, stderr) if part)


def _ms_since(started: float) -> int:
    return round((time.monotonic() - started) * 1000)
