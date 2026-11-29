"""The reasoning summary the professor reads first (backend #12).

Written once the student submits, in the background so submitting stays quick, and again
whenever the professor asks. It describes the work and gives a review priority with
specific reasons. It is never a score, and never says whether a student cheated.
"""

import logging
import re
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import Session

from app.ai.llm import AIUnavailableError, Turn, get_llm
from app.ai.service import load_prompt, trail_context
from app.core.constants import ReviewPriority, SubmissionStatus
from app.core.database import SessionLocal
from app.review.schemas import ConceptSuggestions, ReasoningSummary
from app.submissions.models import Submission

logger = logging.getLogger(__name__)

MAX_SUMMARY_TOKENS = 1500
# A reply that isn't the JSON asked for gets one more try.
ATTEMPTS = 2
JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)
NO_SUMMARY_REASON = "The AI couldn't summarise this submission, so read the full trail."

# Where the background job gets its database session. Tests point it at their database.
open_session: Callable[[], AbstractContextManager[Session]] = SessionLocal


class SummaryDraft(BaseModel):
    """The parts the model writes. The student's confidence and AI declaration are copied
    from the submission instead, and any extra key the model adds is dropped."""

    initial_approach: str
    main_misconception: str | None = None
    ai_suggestions: list[ConceptSuggestions] = []
    revision_change: str
    test_cases: list[str] = []
    interview_synthesis: str
    review_priority: ReviewPriority
    priority_reasons: list[str] = Field(min_length=1)


def write_summary(db: Session, submission: Submission) -> ReasoningSummary:
    """Write the submission's summary with the model and save it.

    Raises AIUnavailableError when the model can't answer, and then saves nothing, so it can
    be tried again. A reply that stays unreadable saves a summary that says so.
    """
    system = f"{load_prompt('summary')}\n\n{trail_context(db, submission)}"
    explanation = _explanation(submission)
    if explanation:
        system = f"{system}\n\n{explanation}"
    llm = get_llm()
    draft = None
    for _ in range(ATTEMPTS):
        reply = llm.reply(
            system=system,
            turns=[Turn(role="user", content="Write the summary as JSON.")],
            max_tokens=MAX_SUMMARY_TOKENS,
        )
        draft = parse_summary(reply)
        if draft is not None:
            break
    summary = _summary(submission, draft)
    submission.summary = summary.model_dump_json()
    db.commit()
    logger.info(
        "Reasoning summary written submission_id=%s from_model=%s", submission.id, bool(draft)
    )
    return summary


def write_summary_later(submission_id: uuid.UUID) -> None:
    """Write the summary after the student submits. Runs after the response is sent, so a
    failure is logged, never raised: the professor can write it again from the review."""
    try:
        with open_session() as db:
            submission = db.get(Submission, submission_id)
            if submission is None or submission.status != SubmissionStatus.SUBMITTED:
                return
            write_summary(db, submission)
    except AIUnavailableError as exc:
        logger.warning("Reasoning summary not written submission_id=%s: %s", submission_id, exc)
    except Exception:
        logger.exception("Reasoning summary failed submission_id=%s", submission_id)


def parse_summary(reply: str) -> SummaryDraft | None:
    """The summary in the model's reply, or None if there's no valid JSON object in it."""
    match = JSON_OBJECT.search(reply)
    if match is None:
        return None
    try:
        return SummaryDraft.model_validate_json(match.group())
    except ValidationError:
        return None


def _summary(submission: Submission, draft: SummaryDraft | None) -> ReasoningSummary:
    student_owned = {
        "confidence": submission.confidence or 1,
        "ai_declaration": submission.ai_declaration or "",
    }
    if draft is not None:
        return ReasoningSummary(**draft.model_dump(), **student_owned)
    # Without a readable reply, say so plainly and send the professor to the trail.
    return ReasoningSummary(
        initial_approach=submission.approach_note or "",
        main_misconception=None,
        ai_suggestions=[],
        revision_change="",
        test_cases=[submission.evaluation_test_case] if submission.evaluation_test_case else [],
        interview_synthesis="",
        review_priority=ReviewPriority.WORTH_REVIEWING,
        priority_reasons=[NO_SUMMARY_REASON],
        **student_owned,
    )


def _explanation(submission: Submission) -> str:
    """Step 5: the follow-up interview and the student's AI declaration."""
    lines = [
        f"Q: {item.get('question', '')}\nA: {item.get('answer', '')}"
        for item in submission.interview_answers or []
    ]
    sections = []
    if lines:
        sections.append("The follow-up interview:\n" + "\n".join(lines))
    if submission.ai_declaration:
        sections.append(f"The student's AI declaration: {submission.ai_declaration}")
    return "\n\n".join(sections)
