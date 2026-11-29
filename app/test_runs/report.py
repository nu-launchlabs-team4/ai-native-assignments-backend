"""Read a JUnit XML report: the format both JUnit's console launcher and pytest write.

The report comes out of the sandbox, where the student's code ran, so it is untrusted.
It is size-capped and a report with a DTD is refused, so no entity can be declared at all.
A student could still forge their own results. Results are context for the professor,
never a score, so a forged one only misleads the student.
"""

from dataclasses import dataclass
from xml.etree import ElementTree

from app.core.constants import (
    MAX_TEST_MESSAGE_CHARS,
    MAX_TEST_REPORT_BYTES,
    MAX_TESTS_PER_RUN,
    CaseOutcome,
)


@dataclass(frozen=True)
class CaseResult:
    # "JsonStringTest.equalStringsAreEqual()" or "test_tree.test_nested".
    name: str
    outcome: CaseOutcome
    # Why it failed or was skipped: the assertion message, or the error's first line.
    message: str | None


def parse_report(report: str) -> list[CaseResult] | None:
    """The report's tests in order, or None if it isn't a readable JUnit XML report."""
    if len(report.encode("utf-8", errors="replace")) > MAX_TEST_REPORT_BYTES:
        return None
    # JUnit and pytest never write a DTD, and refusing one rules out entity tricks.
    if "<!DOCTYPE" in report or "<!ENTITY" in report:
        return None
    try:
        root = ElementTree.fromstring(report)
    except ElementTree.ParseError:
        return None
    if root.tag not in ("testsuite", "testsuites"):
        return None
    return [_case(element) for element in root.iter("testcase")][:MAX_TESTS_PER_RUN]


def _case(element: ElementTree.Element) -> CaseResult:
    owner = (element.get("classname") or "").rsplit(".", 1)[-1]
    name = element.get("name") or "test"
    problem = element.find("failure")
    if problem is None:
        problem = element.find("error")
    skipped = element.find("skipped")
    if problem is not None:
        outcome, detail = CaseOutcome.FAILED, problem
    elif skipped is not None:
        outcome, detail = CaseOutcome.SKIPPED, skipped
    else:
        outcome, detail = CaseOutcome.PASSED, None
    return CaseResult(
        name=f"{owner}.{name}" if owner else name,
        outcome=outcome,
        message=_message(detail) if detail is not None else None,
    )


def _message(element: ElementTree.Element) -> str | None:
    text = element.get("message") or (element.text or "").strip().split("\n", 1)[0]
    return text[:MAX_TEST_MESSAGE_CHARS] or None
