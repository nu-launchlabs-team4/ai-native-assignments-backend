"""A demo class for the professor's analytics (backend #94).

Nine demo classmates in the first demo assignment: seven have submitted (two after the due
date), one is revising and one is still on the attempt. Each submitted one has answers that
changed in revision, a ready-made reasoning summary (no model call), tutor messages that name
questions, and work sessions across the steps. Together they give every class-level number in
the analytics enough students to show, and Class insights two shared misconceptions.

Only made-up @example.com accounts, never real student data. The classmates are rows in our
users table with fixed ids and no Supabase login: nobody signs in as them. Safe to rerun: a
classmate who already has a submission is left as they are.
"""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.models import ChatMessage
from app.assignments.models import Assignment, Enrollment, Question
from app.core.constants import (
    ActivityEventType,
    EvaluationVerdict,
    ReviewPriority,
    Role,
    Step,
    SubmissionStatus,
    SuggestionJudgment,
)
from app.review.schemas import AISuggestion, ConceptSuggestions, ReasoningSummary
from app.sessions.models import ActivityEvent, WorkSession
from app.submissions.models import StepEntry, Submission
from app.users.models import User

# Fixed ids from the email, so a rerun finds the same rows.
NAMESPACE = uuid.UUID("5d2f4b8e-94a1-4c3e-9b0a-0d1e2f3a4b5c")

# The demo assignment's due date when it has none: before the showcase, so some are late.
DUE_AT = datetime(2026, 12, 3, 23, 59, tzinfo=UTC)

# Shared misconceptions, worded the same for each student who has one, so Class insights
# groups them even when the model that groups misconceptions is unavailable.
UPPERCASE = "Thought uppercase vowels don't count, so only lowercase letters were checked"
Y_VOWEL = "Counted y as a vowel"

STARTER = (
    "def count_vowels(text):\n    # Your code here\n    pass\n\n\n"
    'print(count_vowels("Hello World"))\n'
)
LOWER_ONLY = (
    "def count_vowels(text):\n    count = 0\n    for letter in text:\n"
    '        if letter in "aeiou":\n            count += 1\n    return count\n'
)
WITH_LOWER = (
    "def count_vowels(text):\n    count = 0\n    for letter in text.lower():\n"
    '        if letter in "aeiou":\n            count += 1\n    return count\n'
)
WITH_Y = (
    'def count_vowels(text):\n    return sum(1 for letter in text.lower() if letter in "aeiouy")\n'
)
COMPREHENSION = (
    'def count_vowels(text):\n    return sum(1 for letter in text.lower() if letter in "aeiou")\n'
)
MATH = "T(n)=3n+2n+5\nT(n)=5n+5"


@dataclass(frozen=True)
class Classmate:
    email: str
    # Submitted, revising, or still on the attempt.
    stage: Step | None
    confidence: int
    attempt: tuple[str, str, str]
    revision: tuple[str, str, str] | None = None
    verdict: EvaluationVerdict | None = None
    # Hours after the start of the week (Monday Nov 30) that they submitted.
    submitted_hour: int = 0
    priority: ReviewPriority = ReviewPriority.ROUTINE
    reasons: tuple[str, ...] = ()
    misconception: str | None = None
    judgments: tuple[SuggestionJudgment, ...] = ()
    # (student's message, tutor's reply, lines the reply points to in Question 1).
    chats: tuple[tuple[str, str, tuple[int, int] | None], ...] = field(default=())
    # More short back-and-forths with the tutor, so messages per student vary across the class.
    follow_ups: int = 0


WEEK_START = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
A, C, R = SuggestionJudgment.ACCEPTED, SuggestionJudgment.CHANGED, SuggestionJudgment.REJECTED
LOOP = "It loops over each letter and counts the ones in the vowel set."
LOOP_LOWER = "It lowercases the text first, then loops over each letter and counts the vowels."

ASK_RIGHT = "Is my code right?"
POINT_CASE = (
    "In Question 1, look at line 4: what happens to an uppercase letter like the H "
    'in "Hello World" when it reaches your check?',
    (3, 4),
)
POINT_EMPTY = (
    'In Question 1, what does your function return for an empty string ""? '
    "Try it before you change anything.",
    (2, 2),
)
POINT_Y = (
    'In Question 1, check line 2: which letters are in your vowel set, and should "y" be one?',
    (2, 2),
)
POINT_MATH = (
    "In Question 3, which terms can you combine first? Show that step on its own line.",
    None,
)

FOLLOW_UPS = (
    ("Is that better?", "What do you get when you run it on your own test case?"),
    ("I'm still not sure.", "Which part of the question are you unsure about?"),
    (
        "Can you check again?",
        "Try one uppercase word and one empty string, then tell me what you see.",
    ),
)

CLASSMATES: tuple[Classmate, ...] = (
    Classmate(
        "ava.demo@example.com",
        Step.EXPLAIN,
        4,
        (LOWER_ONLY, LOOP, MATH),
        (WITH_LOWER, LOOP_LOWER, MATH),
        EvaluationVerdict.CORRECT,
        30,
        misconception=UPPERCASE,
        judgments=(A, A),
        reasons=(
            "Fixed the uppercase case after the tutor's hint, and explained why in the interview",
        ),
        chats=(
            (ASK_RIGHT, *POINT_CASE),
            (
                "Should I lowercase first?",
                'That\'s one way. What would it change for "HELLO"?',
                None,
            ),
        ),
    ),
    Classmate(
        "ben.demo@example.com",
        Step.EXPLAIN,
        3,
        (LOWER_ONLY, LOOP, "T(n)=3n+2n+5\nT(n)=6n+5"),
        (WITH_LOWER, LOOP_LOWER, MATH),
        EvaluationVerdict.PARTLY_CORRECT,
        40,
        misconception=UPPERCASE,
        judgments=(A, C),
        reasons=("Corrected the algebra in Question 3 and tested uppercase input",),
        chats=((ASK_RIGHT, *POINT_CASE), ("Is my T(n) right?", *POINT_MATH)),
    ),
    Classmate(
        "chloe.demo@example.com",
        Step.EXPLAIN,
        5,
        (COMPREHENSION, "A comprehension keeps it short and readable.", MATH),
        (COMPREHENSION, "A comprehension keeps it short; lower() handles uppercase letters.", MATH),
        EvaluationVerdict.CORRECT,
        26,
        judgments=(R,),
        reasons=("Solid first attempt; tested the tutor's feedback before keeping the code",),
        chats=((ASK_RIGHT, *POINT_EMPTY),),
    ),
    Classmate(
        "diego.demo@example.com",
        Step.EXPLAIN,
        2,
        (WITH_Y, "I count the vowels, including y.", MATH),
        (COMPREHENSION, "I count a, e, i, o and u after lowercasing; y doesn't count.", MATH),
        EvaluationVerdict.CORRECT,
        52,
        priority=ReviewPriority.WORTH_REVIEWING,
        misconception=Y_VOWEL,
        judgments=(A, A, C),
        follow_ups=5,
        reasons=(
            "Rated confidence 2 and kept y as a vowel until the tutor pointed at line 2",
            "The interview answer about y doesn't match the revised code",
        ),
        chats=(
            (ASK_RIGHT, *POINT_Y),
            ("So y is not a vowel here?", "What does the question say about letters like y?", None),
        ),
    ),
    Classmate(
        "emma.demo@example.com",
        Step.EXPLAIN,
        4,
        (WITH_Y, "Loop with lower(), counting aeiouy.", MATH),
        (WITH_LOWER, LOOP_LOWER, MATH),
        EvaluationVerdict.PARTLY_CORRECT,
        62,
        misconception=Y_VOWEL,
        judgments=(C, A),
        reasons=("Removed y from the vowel set after re-reading the question",),
        chats=((ASK_RIGHT, *POINT_Y),),
    ),
    Classmate(
        "farah.demo@example.com",
        Step.EXPLAIN,
        5,
        (LOWER_ONLY, LOOP, "T(n)=5n+5"),
        (WITH_LOWER, LOOP_LOWER, "T(n)=5n+5"),
        EvaluationVerdict.INCORRECT,
        88,
        priority=ReviewPriority.NEEDS_CONVERSATION,
        misconception=UPPERCASE,
        judgments=(A, A, A),
        follow_ups=8,
        reasons=(
            "Judged the feedback incorrect, then pasted 410 characters into the revision",
            "Couldn't explain in the interview why lower() is needed",
            "Question 3 skips every step the question asks for",
        ),
        chats=(
            (ASK_RIGHT, *POINT_CASE),
            (
                "Can you just tell me the fix?",
                'I can\'t write it for you. What does lower() do to "H"?',
                (3, 3),
            ),
        ),
    ),
    Classmate(
        "gabe.demo@example.com",
        Step.EXPLAIN,
        3,
        (COMPREHENSION, "One line with sum() and a generator.", MATH),
        (COMPREHENSION, "One line with sum(); I tested the empty string and got 0.", MATH),
        EvaluationVerdict.CORRECT,
        90,
        priority=ReviewPriority.WORTH_REVIEWING,
        misconception="Expected an empty string to raise an error",
        judgments=(R, C),
        reasons=(
            "Submitted after the due date",
            "Rejected the tutor's suggestion without a test case",
        ),
        chats=((ASK_RIGHT, *POINT_EMPTY),),
    ),
    Classmate(
        "hana.demo@example.com",
        Step.REVISE,
        3,
        (LOWER_ONLY, LOOP, MATH),
        verdict=EvaluationVerdict.PARTLY_CORRECT,
        chats=((ASK_RIGHT, *POINT_CASE),),
    ),
    Classmate("ivan.demo@example.com", Step.ATTEMPT, 2, (STARTER, "", "")),
)


def seed_demo_class(db: Session, assignment: Assignment) -> int:
    """Add the demo classmates and their work to the assignment. Returns how many were new."""
    if assignment.due_at is None:
        assignment.due_at = DUE_AT
    questions = sorted(assignment.questions, key=lambda question: question.position)
    added = 0
    for classmate in CLASSMATES:
        student_id = uuid.uuid5(NAMESPACE, classmate.email)
        if db.get(User, student_id) is None:
            db.add(User(id=student_id, email=classmate.email, role=Role.STUDENT))
        if (
            db.scalar(
                select(Enrollment).where(
                    Enrollment.course_id == assignment.course_id,
                    Enrollment.student_id == student_id,
                )
            )
            is None
        ):
            db.add(Enrollment(course_id=assignment.course_id, student_id=student_id))
        exists = db.scalar(
            select(Submission.id).where(
                Submission.assignment_id == assignment.id, Submission.student_id == student_id
            )
        )
        if exists is None:
            _add_work(db, assignment, questions, student_id, classmate)
            added += 1
    db.flush()
    return added


def _add_work(
    db: Session,
    assignment: Assignment,
    questions: list[Question],
    student_id: uuid.UUID,
    c: Classmate,
) -> None:
    submitted = c.stage == Step.EXPLAIN
    started = WEEK_START + timedelta(hours=c.submitted_hour - 20 if submitted else 50)
    attempt_done = started + timedelta(minutes=40)
    submission = Submission(
        assignment_id=assignment.id,
        student_id=student_id,
        status=SubmissionStatus.SUBMITTED if submitted else SubmissionStatus.IN_PROGRESS,
        current_step=c.stage,
        confidence=c.confidence if c.stage != Step.ATTEMPT else None,
        approach_note="Loop over the letters and count the vowels."
        if c.stage != Step.ATTEMPT
        else None,
        attempt_submitted_at=attempt_done if c.stage != Step.ATTEMPT else None,
        evaluation_verdict=c.verdict,
        evaluation_test_case='count_vowels("HELLO") should be 2' if c.verdict else None,
        submitted_at=WEEK_START + timedelta(hours=c.submitted_hour) if submitted else None,
    )
    db.add(submission)
    db.flush()

    for question, text in zip(questions, c.attempt, strict=False):
        if text:
            db.add(
                StepEntry(
                    submission_id=submission.id,
                    step=Step.ATTEMPT,
                    question_id=question.id,
                    content=text,
                )
            )
    if c.revision:
        for question, text in zip(questions, c.revision, strict=False):
            db.add(
                StepEntry(
                    submission_id=submission.id,
                    step=Step.REVISE,
                    question_id=question.id,
                    content=text,
                )
            )

    if submitted:
        submission.interview_questions = [
            "Why did you lowercase the text, or not?",
            "Which tutor suggestion did you follow or decide against, and why?",
            "What changed between your attempt and your revision?",
        ]
        submission.interview_answers = [
            {"question": question, "answer": "I checked it against my own test cases."}
            for question in submission.interview_questions
        ]
        submission.ai_declaration = "I used the AI tutor for hints on Question 1 and Question 3."
        submission.summary = _summary(c).model_dump_json()

    first_question = questions[0]
    for index, (message, reply, lines) in enumerate(c.chats):
        at = attempt_done + timedelta(minutes=5 + index * 6)
        db.add(
            ChatMessage(submission_id=submission.id, role="student", content=message, created_at=at)
        )
        locations = (
            [
                {
                    "question_id": str(first_question.id),
                    "file": None,
                    "start_line": lines[0],
                    "end_line": lines[1],
                    "note": "Look at how this line handles an uppercase letter.",
                }
            ]
            if lines
            else None
        )
        db.add(
            ChatMessage(
                submission_id=submission.id,
                role="assistant",
                content=reply,
                locations=locations,
                created_at=at + timedelta(seconds=20),
            )
        )

    for index in range(c.follow_ups):
        at = attempt_done + timedelta(minutes=30 + index * 3)
        db.add(
            ChatMessage(
                submission_id=submission.id,
                role="student",
                content=FOLLOW_UPS[index % len(FOLLOW_UPS)][0],
                created_at=at,
            )
        )
        db.add(
            ChatMessage(
                submission_id=submission.id,
                role="assistant",
                content=FOLLOW_UPS[index % len(FOLLOW_UPS)][1],
                created_at=at + timedelta(seconds=20),
            )
        )

    _add_session(db, submission.id, started, c, first_question.id)


def _add_session(
    db: Session, submission_id: uuid.UUID, started: datetime, c: Classmate, question_id: uuid.UUID
) -> None:
    """One work session that moves through the steps the classmate reached."""
    reached = {Step.ATTEMPT: 1, Step.REVISE: 4, Step.EXPLAIN: 5}[c.stage]
    # Minutes spent in each step, a little different per student.
    spread = (35 + c.confidence * 3, 8 + c.confidence, 5, 18 + c.confidence * 2, 9)
    steps = (Step.ATTEMPT, Step.FEEDBACK, Step.EVALUATE, Step.REVISE, Step.EXPLAIN)[:reached]
    session = WorkSession(submission_id=submission_id, started_at=started)
    at = started
    events: list[ActivityEvent] = []
    for step, minutes in zip(steps, spread, strict=False):
        events.append(
            ActivityEvent(
                type=ActivityEventType.SNAPSHOT,
                step=step,
                question_id=question_id,
                occurred_at=at + timedelta(minutes=1),
                detail={"answers": {}},
            )
        )
        at += timedelta(minutes=minutes)
    if c.priority == ReviewPriority.NEEDS_CONVERSATION:
        events.append(
            ActivityEvent(
                type=ActivityEventType.PASTE,
                step=Step.REVISE,
                question_id=question_id,
                occurred_at=at - timedelta(minutes=10),
                detail={"characters": 410},
            )
        )
    session.events = sorted(events, key=lambda event: event.occurred_at)
    session.ended_at = at
    db.add(session)


def _summary(c: Classmate) -> ReasoningSummary:
    """The reasoning summary the model would write, saved as is: no model call in the seed."""
    concepts = ("Uppercase letters", "Empty input", "Simplifying T(n)")
    return ReasoningSummary(
        initial_approach="Looped over the letters and counted the ones in the vowel set.",
        confidence=c.confidence,
        main_misconception=c.misconception,
        ai_suggestions=[
            ConceptSuggestions(
                concept=concepts[index % len(concepts)],
                suggestions=[
                    AISuggestion(text="Test the case the tutor pointed to.", judgment=judgment)
                ],
            )
            for index, judgment in enumerate(c.judgments)
        ],
        revision_change="Changed the vowel check after the tutor's hint."
        if c.revision != tuple(c.attempt)
        else "No changes.",
        test_cases=['count_vowels("HELLO") == 2', 'count_vowels("") == 0'],
        interview_synthesis="The answers match the revised code."
        if c.priority == ReviewPriority.ROUTINE
        else "Some answers don't match the work.",
        ai_declaration="Hints on Question 1 and Question 3.",
        review_priority=c.priority,
        priority_reasons=list(c.reasons) or ["Clear reasoning from attempt to revision"],
    )


def classmate_emails() -> list[str]:
    """The demo classmates' emails, for printing after the seed runs."""
    return [classmate.email for classmate in CLASSMATES]
