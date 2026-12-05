"""Shared fixed values. Change them here, not inline in features."""

from enum import StrEnum


class Step(StrEnum):
    ATTEMPT = "attempt"
    FEEDBACK = "feedback"
    EVALUATE = "evaluate"
    REVISE = "revise"
    EXPLAIN = "explain"


class AIPolicy(StrEnum):
    PROHIBITED = "prohibited"
    PERMITTED = "permitted"
    EXPECTED = "expected"


class HelpLevel(StrEnum):
    HINTS = "hints"
    APPROACH = "approach"
    CONCEPTS = "concepts"


class FinalCheck(StrEnum):
    AI_INTERVIEW = "ai_interview"
    QUESTIONNAIRE = "questionnaire"


class ReviewPriority(StrEnum):
    ROUTINE = "routine"
    WORTH_REVIEWING = "worth_reviewing"
    NEEDS_CONVERSATION = "needs_conversation"


class SuggestionJudgment(StrEnum):
    """What the student did with one of the AI tutor's suggestions, in the reasoning summary."""

    ACCEPTED = "accepted"
    CHANGED = "changed"
    REJECTED = "rejected"


class TrailEntryKind(StrEnum):
    """One kind of entry in a submission's trail, as the professor reads it."""

    ATTEMPT = "attempt"
    CHAT = "chat"
    EVALUATION = "evaluation"
    REVISION = "revision"
    INTERVIEW = "interview"
    DECLARATION = "declaration"


class AnswerType(StrEnum):
    """How a question is answered. The frontend mirrors this in lib/constants.ts."""

    CODE = "code"
    TEXT = "text"
    MATH = "math"
    # One or more labelled links, such as a deployed app and its source repository.
    LINK = "link"
    # Files the student attaches: a photo of a diagram, a PDF of their working, a screenshot.
    FILE = "file"
    # A directed graph drawn in the browser: a precedence graph or a waits-for graph.
    GRAPH = "graph"
    # Several code files in one answer, such as a package of classes and their tests.
    CODE_PROJECT = "code_project"


class MaterialStatus(StrEnum):
    """Where a course material is in being turned from its PDF into topics."""

    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class SubmissionStatus(StrEnum):
    IN_PROGRESS = "in_progress"
    SUBMITTED = "submitted"


class EvaluationVerdict(StrEnum):
    """The student's judgement of the AI feedback in the evaluate step."""

    CORRECT = "correct"
    PARTLY_CORRECT = "partly_correct"
    INCORRECT = "incorrect"


class ActivityEventType(StrEnum):
    """What a work session records. Signals that give the professor context, never flags."""

    PASTE = "paste"
    TAB_LEAVE = "tab_leave"
    TAB_RETURN = "tab_return"
    # Recorded by the backend on every answer save; the browser can't send these.
    SNAPSHOT = "snapshot"
    # Recorded by the backend when the student runs their tests. Context, never a score.
    TEST_RUN = "test_run"


class RunStatus(StrEnum):
    """How a run of the student's tests ended."""

    PASSED = "passed"
    FAILED = "failed"
    # The run finished but found no tests to run.
    NO_TESTS = "no_tests"
    # No results: the code didn't compile, or the test runner crashed.
    ERROR = "error"
    TIMED_OUT = "timed_out"


class CaseOutcome(StrEnum):
    """One test's result in a run."""

    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "skipped"


class Role(StrEnum):
    STUDENT = "student"
    PROFESSOR = "professor"


MAX_PDF_MB = 10

# Link questions (AnswerType.LINK): how many links one question can ask for, and their limits.
MAX_LINKS_PER_QUESTION = 5
MAX_LINK_LABEL_CHARS = 60
MAX_URL_CHARS = 2000

# File questions (AnswerType.FILE): files per answer and caption length. Each file has the
# same size limit as an assignment PDF (MAX_PDF_MB).
MAX_FILES_PER_ANSWER = 5
MAX_FILE_CAPTION_CHARS = 300
MAX_FILE_NAME_CHARS = 200
# How long a signed link to a student's file works.
FILE_LINK_SECONDS = 10 * 60

# Code project questions (AnswerType.CODE_PROJECT): files of code in one answer.
MAX_PROJECT_FILES = 50
MAX_PROJECT_PATH_CHARS = 200
# How much of a project the AI tutor reads: each file, and all of them together.
MAX_PROJECT_FILE_CHARS_FOR_AI = 8_000
MAX_PROJECT_CHARS_FOR_AI = 40_000

# Running a code project's tests (app/test_runs): the languages a sandbox can run (Monaco
# language ids), how long one run may take, and how much of its results are kept.
TEST_RUN_LANGUAGES = ("java", "python")
TEST_RUN_TIMEOUT_SECONDS = 60
MAX_TEST_OUTPUT_CHARS = 20_000
MAX_TEST_MESSAGE_CHARS = 1_000
MAX_TESTS_PER_RUN = 500
MAX_TEST_REPORT_BYTES = 2_000_000
# The runs a submission lists, newest first.
MAX_TEST_RUNS_LISTED = 50

# Professor analytics (app/analytics): a class-level number from fewer students than this is
# hidden, so no single student can be picked out of it.
MIN_STUDENTS_FOR_AGGREGATES = 5
# The attention list: published assignments due within this many hours, and how long a
# submission's summary may still be being written in the background before it counts as failed.
DUE_SOON_HOURS = 48
SUMMARY_GRACE_MINUTES = 2

# The most points an assignment can be worth.
MAX_ASSIGNMENT_POINTS = 10_000

# A question's grading rubric: criteria, each with a title, a description and points.
MAX_RUBRIC_CRITERIA = 20
MAX_RUBRIC_TITLE_CHARS = 120
MAX_RUBRIC_DESCRIPTION_CHARS = 1000
MAX_RUBRIC_POINTS = 1000

# Graph questions (AnswerType.GRAPH): a directed graph of named nodes and arrows.
MAX_GRAPH_NODES = 26
MAX_GRAPH_EDGES = 100
MAX_GRAPH_NODE_LABEL_CHARS = 20
MAX_GRAPH_EDGE_LABEL_CHARS = 40

# Work sessions: the most events one request may send, and how long a session can sit
# idle before the next activity starts a new one.
MAX_EVENTS_PER_BATCH = 100
SESSION_IDLE_MINUTES = 30

RATE_LIMIT_DEFAULT = "60/minute"
RATE_LIMIT_AI = "20/minute"
RATE_LIMIT_PDF_UPLOAD = "10/hour"
# Students attach several files per assignment, and replace them while revising.
RATE_LIMIT_FILE_UPLOAD = "60/hour"
# Each test run starts a sandbox, so runs are limited per minute and per hour.
RATE_LIMIT_TEST_RUN = "10/minute;60/hour"
# Sign-up, log-in, refresh and log-out. Low, to slow down password guessing.
RATE_LIMIT_AUTH = "10/minute"

# Session cookies. The frontend's SESSION_COOKIES uses the same names.
ACCESS_TOKEN_COOKIE = "access_token"
REFRESH_TOKEN_COOKIE = "refresh_token"
# Supabase refresh tokens are single-use and rotate on every refresh, so a long
# cookie lifetime only keeps an active person logged in.
REFRESH_COOKIE_MAX_AGE_SECONDS = 30 * 24 * 60 * 60

# Course materials (app/materials): lecture PDFs turned into topics with practice questions.
# Pages per model call, so each reply fits; and the most pages read from one PDF.
MATERIAL_PAGES_PER_CHUNK = 8
MATERIAL_MAX_PAGES = 100
MAX_MATERIAL_TOPICS = 60
MAX_MATERIAL_TOPIC_CHARS = 20_000
MAX_PRACTICE_PER_TOPIC = 3
MAX_PRACTICE_CHARS = 1000
# A material still processing after this long was cut off (a restart, say) and can be retried.
MATERIAL_STALE_MINUTES = 15
# The passage a student quotes when asking the tutor about a material.
MAX_QUOTE_CHARS = 2000
# The tutor for course materials: how much of the material it reads, and how long it answers.
MAX_MATERIAL_CONTEXT_CHARS = 30_000
MAX_MATERIAL_REPLY_TOKENS = 900
