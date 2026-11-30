"""Turn an assignment handout's text into a draft's questions (backend #8 and #80).

The model splits the text into questions in order and picks each one's answer type: code
(with its language), written text, math, a file or links. It also reads the due date and the
points. The professor reviews the draft before publishing, so anything odd in the reply is
made safe here rather than refused.
"""

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ValidationError

from app.ai.llm import Turn, get_llm
from app.core.constants import (
    MAX_ASSIGNMENT_POINTS,
    MAX_LINK_LABEL_CHARS,
    MAX_LINKS_PER_QUESTION,
    AnswerType,
)

PROMPT = Path(__file__).parent / "prompts" / "pdf_questions.txt"
MAX_DETECT_TOKENS = 8000
# A reply that isn't the JSON asked for gets one more try.
ATTEMPTS = 2
JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)
DETECTED_TYPES = (
    AnswerType.CODE,
    AnswerType.TEXT,
    AnswerType.MATH,
    AnswerType.FILE,
    AnswerType.LINK,
)
# A link question the model didn't name the links of.
DEFAULT_LINK_LABEL = "Link"
# A due date without a time is due at the end of that day.
END_OF_DAY = time(23, 59)
TIME_OF_DAY = re.compile(r"^(\d{1,2}):(\d{2})$")
# Monaco's id for code in a language the handout doesn't name.
UNKNOWN_LANGUAGE = "plaintext"


@dataclass(frozen=True)
class DetectedQuestion:
    prompt: str
    answer_type: AnswerType
    language: str | None
    link_labels: list[str] | None = None


@dataclass(frozen=True)
class DueDate:
    """The due date as the handout gives it: the year and the time may be missing."""

    month: int
    day: int
    year: int | None = None
    time: str | None = None


@dataclass(frozen=True)
class DetectedAssignment:
    title: str
    instructions: str
    questions: list[DetectedQuestion] = field(default_factory=list)
    due: DueDate | None = None
    points: int | None = None


class _Reply(BaseModel):
    title: str = ""
    instructions: str = ""
    due: dict[str, object] | None = None
    points: float | None = None
    questions: list[dict[str, object]] = []


def detect_questions(text: str) -> DetectedAssignment | None:
    """The handout's title, instructions and questions, or None if the model's reply stays
    unreadable. Raises AIUnavailableError when the model can't answer."""
    llm = get_llm()
    for _ in range(ATTEMPTS):
        reply = llm.reply(
            system=f"{PROMPT.read_text(encoding='utf-8')}\n\nThe handout:\n{text}",
            turns=[Turn(role="user", content="Turn the handout into the draft as JSON.")],
            max_tokens=MAX_DETECT_TOKENS,
        )
        detected = parse_detected(reply)
        if detected is not None:
            return detected
    return None


def parse_detected(reply: str) -> DetectedAssignment | None:
    """The draft in the model's reply, or None if there's no readable JSON object in it."""
    match = JSON_OBJECT.search(reply)
    if match is None:
        return None
    try:
        parsed = _Reply.model_validate(json.loads(match.group()))
    except (json.JSONDecodeError, ValidationError):
        return None
    questions = [q for item in parsed.questions if (q := _question(item)) is not None]
    return DetectedAssignment(
        title=parsed.title.strip(),
        instructions=parsed.instructions.strip(),
        questions=questions,
        due=_due(parsed.due),
        points=_points(parsed.points),
    )


def due_at(due: DueDate | None, timezone: str, now: datetime) -> datetime | None:
    """When the assignment is due, in the course's time zone. A date without a year is the
    next one from today there; a date without a time is due at 11:59 PM. None if it isn't a
    real date."""
    if due is None:
        return None
    zone = _zone(timezone)
    today = now.astimezone(zone).date()
    clock = _time_of_day(due.time) or END_OF_DAY
    year = due.year or today.year
    try:
        day = date(year, due.month, due.day)
        if due.year is None and day < today:
            day = date(year + 1, due.month, due.day)
    except ValueError:
        return None
    return datetime.combine(day, clock, tzinfo=zone)


def _due(raw: dict[str, object] | None) -> DueDate | None:
    if not raw:
        return None
    month, day, year = (_whole(raw.get(key)) for key in ("month", "day", "year"))
    if month is None or day is None:
        return None
    clock = raw.get("time")
    return DueDate(month=month, day=day, year=year, time=str(clock) if clock else None)


def _points(raw: float | None) -> int | None:
    if raw is None or raw < 0 or raw > MAX_ASSIGNMENT_POINTS:
        return None
    return round(raw)


def _whole(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _time_of_day(raw: str | None) -> time | None:
    match = TIME_OF_DAY.match(raw or "")
    if match is None:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    return time(hour, minute) if hour < 24 and minute < 60 else None


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def _question(item: dict[str, object]) -> DetectedQuestion | None:
    prompt = str(item.get("prompt") or "").strip()
    if not prompt:
        return None
    raw_type = str(item.get("answer_type") or "")
    answer_type = next((t for t in DETECTED_TYPES if t.value == raw_type), AnswerType.TEXT)
    language = str(item.get("language") or "").strip().lower() or None
    if answer_type == AnswerType.CODE:
        language = language or UNKNOWN_LANGUAGE
    else:
        language = None
    labels = _link_labels(item.get("link_labels")) if answer_type == AnswerType.LINK else None
    return DetectedQuestion(
        prompt=prompt, answer_type=answer_type, language=language, link_labels=labels
    )


def _link_labels(raw: object) -> list[str]:
    """The link names, distinct and within the limits; at least one."""
    labels: list[str] = []
    for item in raw if isinstance(raw, list) else []:
        label = str(item).strip()[:MAX_LINK_LABEL_CHARS]
        if label and label.casefold() not in {existing.casefold() for existing in labels}:
            labels.append(label)
    return labels[:MAX_LINKS_PER_QUESTION] or [DEFAULT_LINK_LABEL]
