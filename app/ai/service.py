"""Business logic for the AI tutor and the follow-up interview. Routes stay thin."""

import logging
import re
import uuid
from pathlib import Path

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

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


def _student_context(
    submission: Submission, latest_runs: dict[uuid.UUID, TestRun] | None = None
) -> str:
    """Build context using only this assignment and this student's saved work."""
    assignment = submission.assignment
    questions = {question.id: question for question in assignment.questions}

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


def _review_reply(llm: LanguageModel, reply: str, context: str) -> str:
    """Rewrite a reply that contains a complete assignment solution."""
    reviewed = llm.reply(
        system=(
            "You are an academic-integrity reviewer for an AI tutor. "
            "Review the tutor reply against the assignment and student context. "
            "If the reply gives a complete solution, finished function, full code, "
            "or final answer, rewrite it as a concise hint that asks the student "
            "to do the key reasoning themselves. Otherwise preserve its helpful "
            "meaning. Keep its Markdown and LaTeX formatting. Never add a solution. "
            "Return only the final student-facing reply."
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

    if (
        submission.attempt_submitted_at is None
        or submission.current_step == Step.EXPLAIN
        or submission.status == SubmissionStatus.SUBMITTED
        or submission.assignment.ai_policy == AIPolicy.PROHIBITED
        or submission.current_step not in (Step.FEEDBACK, Step.EVALUATE, Step.REVISE)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=CHAT_NOT_AVAILABLE,
        )

    try:
        llm = get_llm()
    except AIUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc

    prompt = load_prompt(submission.assignment.help_level.value)
    context = _student_context(submission, test_runs.latest_runs(db, submission.id))

    previous_messages = db.scalars(
        select(ChatMessage)
        .where(ChatMessage.submission_id == submission.id)
        .order_by(ChatMessage.created_at, ChatMessage.id)
    ).all()

    student_message = ChatMessage(
        submission_id=submission.id,
        role="student",
        content=message,
    )
    db.add(student_message)
    db.commit()

    history = [
        Turn(role="assistant" if item.role == "assistant" else "user", content=item.content)
        for item in previous_messages
    ]
    history.append(Turn(role="user", content=message))

    try:
        draft_reply = llm.reply(
            system=(
                f"{prompt}\n\n{load_prompt('chat_format')}\n\n"
                "Use only the assignment and student context supplied below. "
                "Do not reveal a complete solution.\n\n"
                f"{context}"
            ),
            turns=history,
            max_tokens=MAX_REPLY_TOKENS,
        )
        if not draft_reply:
            raise AIUnavailableError("The AI tutor returned an empty response")
        reply = _review_reply(llm, draft_reply, context)
    except AIUnavailableError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc

    assistant_message = ChatMessage(
        submission_id=submission.id,
        role="assistant",
        content=reply,
        # From the checked reply, so the notes point the same way it does.
        locations=find_locations(llm, reply, submission) or None,
    )
    db.add(assistant_message)
    db.commit()
    db.refresh(assistant_message)

    return assistant_message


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
    messages = db.scalars(
        select(ChatMessage)
        .where(ChatMessage.submission_id == submission.id)
        .order_by(ChatMessage.created_at.desc(), ChatMessage.id)
        .limit(MAX_CHAT_MESSAGES_FOR_INTERVIEW)
    ).all()
    if messages:
        lines = [
            f"{'Student' if m.role == 'student' else 'Tutor'}: "
            f"{m.content[:MAX_CHAT_CHARS_FOR_INTERVIEW]}"
            for m in reversed(messages)
        ]
        sections.append("Their conversation with the AI tutor:\n" + "\n".join(lines))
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
