"""Business logic for the AI tutor and the follow-up interview. Routes stay thin."""

import logging
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.ai.file_images import FilePage, answer_images
from app.ai.llm import AIUnavailableError, LanguageModel, Turn, get_llm
from app.ai.locations import find_locations
from app.ai.models import ChatMessage
from app.ai.schemas import ChatHistoryOut, ChatMessageOut, InterviewQuestionsOut
from app.assignments.models import Assignment
from app.core.constants import AIPolicy, Step, SubmissionStatus
from app.core.security import CurrentUser
from app.submissions import answers as answer_rules
from app.submissions.models import Submission
from app.submissions.schemas import MAX_INTERVIEW_QUESTION_CHARS
from app.test_runs import service as test_runs
from app.test_runs.models import TestRun

logger = logging.getLogger(__name__)

MAX_REPLY_TOKENS = 700
PROMPT_DIR = Path(__file__).parent / "prompts"
CHAT_NOT_AVAILABLE = "AI chat is not available for this submission"
ATTEMPT_FIRST = "Hand in your attempt first: the tutor's feedback is on your attempt"
# What the reviewer answers when a tutor reply can go out unchanged.
KEEP_REPLY = "KEEP"
# Before the attempt the tutor only explains the questions (backend #97), and the reviewer
# holds it to that.
QUESTION_HELP_REVIEW_RULE = (
    "The student hasn't submitted their attempt yet, so the tutor may only help them "
    "understand the questions. If the reply also suggests an approach, an algorithm or the "
    "steps to solve a question, gives code, pseudocode or a formula for the task, says "
    "whether the student's work is right, or hints at what work they shared gets wrong or "
    "misses (such as stressing or asking about the part it misses), rewrite it to explain "
    "only what the question asks, "
    "and say that feedback on their work comes after they submit their attempt. "
)
SUBMISSION_NOT_FOUND = "Submission not found"
INTERVIEW_NOT_YET = "The follow-up questions come in step 5"

INTERVIEW_QUESTION_COUNT = 3
MAX_INTERVIEW_TOKENS = 600
# How much of the tutor conversation the interview writer reads: the latest messages, each cut.
MAX_CHAT_MESSAGES_FOR_INTERVIEW = 20
MAX_CHAT_CHARS_FOR_INTERVIEW = 600
# Used when the model gives fewer than three usable questions. Still about the student's own
# work, so step 5 never blocks on a bad reply.
FALLBACK_QUESTIONS = (
    "Pick one decision in your final answer and explain why you made it that way and not another.",
    "What changed between your attempt and your revision, and what made you change it?",
    "Which suggestion from the AI tutor did you follow or decide against, and why?",
)
BEFORE_ATTEMPT_LABEL = " (before the attempt, about the questions)"
LIST_MARKER = re.compile(r"^\s*(?:\d+[.):]|[-*•])\s*")


def load_prompt(name: str) -> str:
    """Load a system prompt, such as a help level's tutor instructions or the chat's formatting."""
    prompt_path = PROMPT_DIR / f"{name}.txt"
    try:
        return prompt_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="The AI tutor prompt is unavailable",
        ) from exc


def _assignment_sections(submission: Submission) -> list[str]:
    """The assignment as the professor wrote it: its instructions and questions, no student work."""
    assignment = submission.assignment
    sections = [
        f"Assignment: {assignment.title}",
        f"Instructions: {assignment.instructions}",
        "Assignment questions:",
    ]
    previous = assignment.previous_assignment
    if previous is not None and submission.started_from_submission_id is not None:
        sections.insert(
            2,
            f'This assignment builds on the student\'s earlier assignment "{previous.title}", '
            f"which asked: {previous.instructions[:500] or '(no instructions)'}. Their submitted "
            "answers to it were this attempt's starting point.",
        )

    for question in assignment.questions:
        sections.append(
            f"Question {question.position} ({question.answer_type.value}): {question.prompt}"
        )
        if question.starter_code:
            sections.append(f"Starter code: {question.starter_code}")
        if question.rubric:
            # Criteria without points: the tutor points feedback at them and never scores.
            criteria = "; ".join(
                f"{c['title']}" + (f" ({c['description']})" if c.get("description") else "")
                for c in question.rubric
            )
            sections.append(
                f"The professor grades question {question.position} on: {criteria}. Point "
                "your feedback at these criteria. Never give a score or a grade."
            )
        if question.link_labels:
            # The tutor can't open links, so it asks about the work instead of reviewing a site.
            sections.append(
                f"The student answers with links ({', '.join(question.link_labels)}). You can't "
                "open them: ask about their decisions and what they built, not what the page shows."
            )
    return sections


def _student_context(
    submission: Submission, latest_runs: dict[uuid.UUID, TestRun] | None = None
) -> str:
    """Build context using only this assignment and this student's saved work."""
    assignment = submission.assignment
    questions = {question.id: question for question in assignment.questions}
    sections = _assignment_sections(submission)

    for step, label in (
        (Step.ATTEMPT, "Student's original attempt"),
        (Step.REVISE, "Student's revision"),
    ):
        answers = submission.answers_for(step)
        if not answers:
            continue

        sections.append(f"{label}:")
        for question_id, answer in answers.items():
            question = questions.get(question_id)
            if question is not None:
                shown = answer_rules.describe(question, answer)
                sections.append(f"Question {question.position} answer:\n{shown}")

    for question in assignment.questions:
        run = (latest_runs or {}).get(question.id)
        if run is not None:
            sections.append(test_runs.describe_for_tutor(question.position, run))

    if submission.approach_note:
        sections.append(f"Student's approach note: {submission.approach_note}")

    return "\n\n".join(sections)


def _review_reply(llm: LanguageModel, reply: str, context: str, before_attempt: bool) -> str:
    """Rewrite a reply that contains a complete assignment solution, or, before the attempt,
    anything beyond explaining the questions."""
    rule = QUESTION_HELP_REVIEW_RULE if before_attempt else ""
    reviewed = llm.reply(
        system=(
            "You are an academic-integrity reviewer for an AI tutor. "
            "Review the tutor reply against the assignment and student context. "
            "If the reply gives a complete solution, finished function, full code, "
            "or final answer, rewrite it as a concise hint that asks the student "
            f"to do the key reasoning themselves. {rule}Keep its Markdown and LaTeX "
            "formatting in a rewrite, and never add a solution. "
            f"If the reply needs no change, answer with only the word {KEEP_REPLY}. "
            "Otherwise answer with only the rewritten reply the student will read, with "
            "nothing about your review."
        ),
        turns=[
            Turn(
                role="user",
                content=(
                    f"Assignment and student context:\n{context}\n\nTutor reply to review:\n{reply}"
                ),
            )
        ],
        max_tokens=MAX_REPLY_TOKENS,
    )
    # A fine reply goes out exactly as written, so the review never adds its own comments.
    if reviewed.strip().rstrip(".").upper() == KEEP_REPLY:
        return reply
    return reviewed or "Which part of your approach would you like to examine next?"


def get_history(db: Session, student: CurrentUser, submission_id: uuid.UUID) -> ChatHistoryOut:
    """The student's conversation with the tutor on their submission, oldest first."""
    owned = db.scalar(
        select(Submission.id).where(
            Submission.id == submission_id, Submission.student_id == uuid.UUID(student.id)
        )
    )
    if owned is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Submission not found")
    messages = db.scalars(
        select(ChatMessage)
        .where(ChatMessage.submission_id == submission_id)
        .order_by(ChatMessage.created_at, ChatMessage.id)
    )
    return ChatHistoryOut(messages=[ChatMessageOut.model_validate(message) for message in messages])


def send_message(
    db: Session,
    student: CurrentUser,
    submission_id: uuid.UUID,
    message: str,
) -> ChatMessage:
    """Validate access, ask the tutor, and persist both sides of the exchange."""
    submission = _load_owned(db, student, submission_id)
    before_attempt = _chat_open_before_attempt(submission)
    llm = _llm_or_503()
    history = _history(db, submission)

    student_message = ChatMessage(
        submission_id=submission.id,
        role="student",
        content=message,
    )
    db.add(student_message)
    db.commit()

    try:
        reply, locations = _tutor_reply(db, llm, submission, before_attempt, history, message)
    except HTTPException:
        db.rollback()
        raise
    return _save_reply(db, submission, reply, locations)


def first_feedback(db: Session, student: CurrentUser, submission_id: uuid.UUID) -> ChatMessage:
    """The tutor's first feedback on the attempt, written as soon as it's handed in, so the
    student isn't left wondering what to ask. Only once: asking again returns the same reply.
    It's the tutor's message alone; no student message is made up to go before it."""
    submission = _load_owned(db, student, submission_id)
    if _chat_open_before_attempt(submission):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=ATTEMPT_FIRST)
    existing = db.scalar(
        select(ChatMessage)
        .where(
            ChatMessage.submission_id == submission.id,
            ChatMessage.role == "assistant",
            ChatMessage.created_at >= submission.attempt_submitted_at,
        )
        .order_by(ChatMessage.created_at, ChatMessage.id)
        .limit(1)
    )
    if existing is not None:
        return existing
    llm = _llm_or_503()
    # The request is the app's, not the student's, so it isn't saved as a message of theirs.
    request = load_prompt("first_feedback")
    reply, locations = _tutor_reply(db, llm, submission, False, _history(db, submission), request)
    return _save_reply(db, submission, reply, locations)


def _llm_or_503() -> LanguageModel:
    try:
        return get_llm()
    except AIUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc


def _history(db: Session, submission: Submission) -> list[Turn]:
    """The conversation so far, oldest first, as turns for the model."""
    previous_messages = db.scalars(
        select(ChatMessage)
        .where(ChatMessage.submission_id == submission.id)
        .order_by(ChatMessage.created_at, ChatMessage.id)
    ).all()
    return [
        Turn(role="assistant" if item.role == "assistant" else "user", content=item.content)
        for item in previous_messages
    ]


def _tutor_reply(
    db: Session,
    llm: LanguageModel,
    submission: Submission,
    before_attempt: bool,
    history: list[Turn],
    request: str,
) -> tuple[str, list[dict[str, object]] | None]:
    """The tutor's checked reply to `request` after `history`, and where it points in the
    student's code. 503 when the model can't answer."""
    pages: list[FilePage] = []
    if before_attempt:
        # Only the questions: the tutor never sees, or judges, work the student hasn't submitted.
        prompt = load_prompt("question_help")
        context = "\n\n".join(_assignment_sections(submission))
    else:
        prompt = load_prompt(submission.assignment.help_level.value)
        context = _student_context(submission, test_runs.latest_runs(db, submission.id))
        # The pages of this student's own uploaded files, so the tutor reads handwriting and
        # diagrams instead of only their names.
        pages = answer_images(submission)
        if pages:
            context += "\n\n" + _pages_note(pages)
    turns = [
        *history,
        Turn(role="user", content=request, images=tuple(page.image for page in pages)),
    ]

    try:
        draft_reply = llm.reply(
            system=(
                f"{prompt}\n\n{load_prompt('chat_format')}\n\n"
                "Use only the context supplied below. "
                "Do not reveal a complete solution.\n\n"
                f"{context}"
            ),
            turns=turns,
            max_tokens=MAX_REPLY_TOKENS,
        )
        if not draft_reply:
            raise AIUnavailableError("The AI tutor returned an empty response")
        reply = _review_reply(llm, draft_reply, context, before_attempt)
    except AIUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    # From the checked reply, so the notes point the same way it does. Before the attempt
    # there's no work to point into.
    locations = None if before_attempt else find_locations(llm, reply, submission) or None
    return reply, locations


def _save_reply(
    db: Session, submission: Submission, reply: str, locations: list[dict[str, object]] | None
) -> ChatMessage:
    assistant_message = ChatMessage(
        submission_id=submission.id, role="assistant", content=reply, locations=locations
    )
    db.add(assistant_message)
    db.commit()
    db.refresh(assistant_message)
    return assistant_message


def _pages_note(pages: list[FilePage]) -> str:
    """Tells the tutor what each attached picture is, in the order they're attached."""
    lines = "\n".join(f"{number}. {page.label}" for number, page in enumerate(pages, start=1))
    return (
        "The student's uploaded files are attached as pictures, in this order. They may be "
        "handwritten. Read them like the rest of the student's work, and point to a page when "
        f"you refer to it:\n{lines}"
    )


def _chat_open_before_attempt(submission: Submission) -> bool:
    """Whether the tutor answers, and in which mode: True for questions only, during the attempt;
    False for feedback on the work, from the feedback step to the revision. 403 otherwise."""
    assignment = submission.assignment
    if (
        submission.status != SubmissionStatus.SUBMITTED
        and assignment.ai_policy != AIPolicy.PROHIBITED
    ):
        if submission.attempt_submitted_at is None:
            if submission.current_step == Step.ATTEMPT and assignment.question_help:
                return True
        elif submission.current_step in (Step.FEEDBACK, Step.EVALUATE, Step.REVISE):
            return False
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=CHAT_NOT_AVAILABLE)


def asked_before_attempt(submission: Submission, sent: datetime) -> bool:
    """Whether a chat message came before the student submitted their attempt, so it was about
    the questions only."""
    attempted = submission.attempt_submitted_at
    return attempted is None or _utc(sent) < _utc(attempted)


def _utc(moment: datetime) -> datetime:
    # SQLite gives back naive times; they're stored as UTC.
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def get_interview_questions(
    db: Session, student: CurrentUser, submission_id: uuid.UUID
) -> InterviewQuestionsOut:
    """Step 5's three follow-up questions, written once from this student's own work.

    They're saved on the submission, so a reload shows the same questions.
    """
    submission = _load_owned(db, student, submission_id)
    if submission.interview_questions:
        return InterviewQuestionsOut(questions=submission.interview_questions)
    if submission.status == SubmissionStatus.SUBMITTED or submission.current_step != Step.EXPLAIN:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=INTERVIEW_NOT_YET)

    try:
        reply = get_llm().reply(
            system=f"{load_prompt('interview')}\n\n{trail_context(db, submission)}",
            turns=[Turn(role="user", content="Write the three follow-up questions.")],
            max_tokens=MAX_INTERVIEW_TOKENS,
        )
    except AIUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc

    questions = parse_interview_questions(reply)
    submission.interview_questions = questions
    db.commit()
    logger.info("Interview questions written submission_id=%s", submission.id)
    return InterviewQuestionsOut(questions=questions)


def parse_interview_questions(reply: str) -> list[str]:
    """Three questions from the model's reply, one per line, topped up with fallbacks."""
    lines = [LIST_MARKER.sub("", line).strip().strip('"') for line in reply.splitlines()]
    # Headings such as "Here are the questions:" aren't questions.
    lines = [line for line in lines if len(line) >= 10 and not line.endswith(":")]
    # Prefer real questions when there are any; some good ones start "Explain…" instead.
    if any(line.endswith("?") for line in lines):
        lines = [line for line in lines if line.endswith("?")]
    questions: list[str] = []
    for line in lines:
        if line not in questions:
            questions.append(line[:MAX_INTERVIEW_QUESTION_CHARS])
    for fallback in FALLBACK_QUESTIONS:
        if len(questions) >= INTERVIEW_QUESTION_COUNT:
            break
        questions.append(fallback)
    return questions[:INTERVIEW_QUESTION_COUNT]


def trail_context(db: Session, submission: Submission) -> str:
    """The student's whole trail for the interview and the summary: their answers and test
    runs, their judgement of the tutor's feedback, and their conversation with the tutor."""
    sections = [_student_context(submission, test_runs.latest_runs(db, submission.id))]
    if submission.evaluation_verdict is not None:
        verdict = submission.evaluation_verdict.value.replace("_", " ")
        sections.append(
            f"The student judged the tutor's feedback {verdict}, backed by this test case: "
            f"{submission.evaluation_test_case or '(none)'}"
        )
    if submission.revision_reasons:
        positions = {
            str(question.id): question.position for question in submission.assignment.questions
        }
        lines = [
            f"Question {positions[question_id]}: {reason}"
            for question_id, reason in sorted(
                submission.revision_reasons.items(), key=lambda item: positions.get(item[0], 0)
            )
            if question_id in positions
        ]
        if lines:
            sections.append("Why the student changed each revised answer:\n" + "\n".join(lines))
    messages = db.scalars(
        select(ChatMessage)
        .where(ChatMessage.submission_id == submission.id)
        .order_by(ChatMessage.created_at.desc(), ChatMessage.id)
        .limit(MAX_CHAT_MESSAGES_FOR_INTERVIEW)
    ).all()
    if messages:
        lines = [
            f"{'Student' if m.role == 'student' else 'Tutor'}"
            f"{BEFORE_ATTEMPT_LABEL if asked_before_attempt(submission, m.created_at) else ''}: "
            f"{m.content[:MAX_CHAT_CHARS_FOR_INTERVIEW]}"
            for m in reversed(messages)
        ]
        sections.append(
            "Their conversation with the AI tutor. Messages marked before the attempt were "
            "about understanding the questions, which is normal and not a concern:\n"
            + "\n".join(lines)
        )
    return "\n\n".join(sections)


def _load_owned(db: Session, student: CurrentUser, submission_id: uuid.UUID) -> Submission:
    """The student's own submission with its assignment, questions and answers."""
    submission = db.scalar(
        select(Submission)
        .where(Submission.id == submission_id, Submission.student_id == uuid.UUID(student.id))
        .options(
            selectinload(Submission.assignment).selectinload(Assignment.questions),
            selectinload(Submission.entries),
        )
    )
    if submission is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=SUBMISSION_NOT_FOUND)
    return submission
