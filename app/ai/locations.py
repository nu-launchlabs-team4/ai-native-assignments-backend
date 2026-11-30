"""Where a tutor reply points in the student's code (backend #85), so the editor can highlight
those lines with the tutor's note on hover.

After the tutor's reply is written and checked, one short model call reads it next to the
student's numbered code and lists the places it points to. It only runs when the assignment has
code answers and the reply names a line, so most replies cost no extra call. Every location is
checked against the student's saved answer; any that don't fit are dropped. A failed call just
means no highlights: the reply itself is never held up.
"""

import json
import logging
import re
from pathlib import Path

from pydantic import BaseModel, ValidationError

from app.ai.llm import AIUnavailableError, LanguageModel, Turn
from app.assignments.models import Question
from app.core.constants import AnswerType
from app.submissions import answers as answer_rules
from app.submissions.models import Submission

logger = logging.getLogger(__name__)

PROMPT = Path(__file__).parent / "prompts" / "locations.txt"
MAX_TOKENS = 600
MAX_LOCATIONS = 5
MAX_NOTE_CHARS = 160
CODE_TYPES = (AnswerType.CODE, AnswerType.CODE_PROJECT)
# The tutor cites lines as "line 4" or "lines 2–4" (backend #84). Without one, nothing to mark.
LINE_MENTION = re.compile(r"\blines?\s+\d+", re.IGNORECASE)
JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)


class _Reply(BaseModel):
    locations: list[dict[str, object]] = []


def find_locations(
    llm: LanguageModel, reply: str, submission: Submission
) -> list[dict[str, object]]:
    """The places in the student's code the reply points to, ready to store and send:
    [{"question_id", "file", "start_line", "end_line", "note"}]."""
    code = _code_answers(submission)
    if not code or not LINE_MENTION.search(reply):
        return []
    context = "\n\n".join(
        f"Question {question.position}:\n{answer_rules.describe(question, answer)}"
        for question, answer in code
    )
    try:
        raw = llm.reply(
            system=f"{PROMPT.read_text(encoding='utf-8')}\n\nThe student's code:\n{context}",
            turns=[Turn(role="user", content=f"The tutor's reply:\n{reply}")],
            max_tokens=MAX_TOKENS,
        )
    except AIUnavailableError as exc:
        logger.warning("Feedback locations not found: %s", exc)
        return []
    return parse_locations(raw, code)


def parse_locations(raw: str, code: list[tuple[Question, str]]) -> list[dict[str, object]]:
    """The model's locations that fit the student's code: a code question by its number, a file
    that's in the project, lines that exist. Anything else is dropped."""
    match = JSON_OBJECT.search(raw)
    if match is None:
        return []
    try:
        parsed = _Reply.model_validate(json.loads(match.group()))
    except (json.JSONDecodeError, ValidationError):
        return []
    by_position = {question.position: (question, answer) for question, answer in code}
    found: list[dict[str, object]] = []
    for item in parsed.locations:
        location = _location(item, by_position)
        if location is not None and location not in found:
            found.append(location)
    return found[:MAX_LOCATIONS]


def _location(
    item: dict[str, object], by_position: dict[int, tuple[Question, str]]
) -> dict[str, object] | None:
    position, start, end = (item.get(key) for key in ("question", "start_line", "end_line"))
    note = str(item.get("note") or "").strip()
    if not all(isinstance(n, int) and not isinstance(n, bool) for n in (position, start, end)):
        return None
    if position not in by_position or not note:
        return None
    question, answer = by_position[position]
    file = item.get("file") if question.answer_type == AnswerType.CODE_PROJECT else None
    code = _file_code(question, answer, file)
    if code is None or not 1 <= start <= end <= len(code.split("\n")):
        return None
    # One short pointer, never a block of code.
    note = " ".join(note.split())[:MAX_NOTE_CHARS]
    return {
        "question_id": str(question.id),
        "file": file,
        "start_line": start,
        "end_line": end,
        "note": note,
    }


def _file_code(question: Question, answer: str, file: object) -> str | None:
    if question.answer_type == AnswerType.CODE:
        return answer
    if not isinstance(file, str):
        return None
    return answer_rules.parse_project(answer).get(file)


def _code_answers(submission: Submission) -> list[tuple[Question, str]]:
    """Each code question with the student's latest saved answer: the revision if there is one."""
    revision, attempt = submission.revision_answers, submission.attempt_answers
    code: list[tuple[Question, str]] = []
    for question in sorted(submission.assignment.questions, key=lambda q: q.position):
        answer = revision.get(question.id) or attempt.get(question.id)
        if question.answer_type in CODE_TYPES and answer and answer.strip():
            code.append((question, answer))
    return code
