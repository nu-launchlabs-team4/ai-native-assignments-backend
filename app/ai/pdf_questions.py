"""Turn an assignment handout's text into a draft's questions (backend #8).

The model splits the text into questions in order and picks each one's answer type: code
(with its language), written text or math. The professor reviews the draft before
publishing, so anything odd in the reply is made safe here rather than refused.
"""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, ValidationError

from app.ai.llm import Turn, get_llm
from app.core.constants import AnswerType

PROMPT = Path(__file__).parent / "prompts" / "pdf_questions.txt"
MAX_DETECT_TOKENS = 8000
# A reply that isn't the JSON asked for gets one more try.
ATTEMPTS = 2
JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)
DETECTED_TYPES = (AnswerType.CODE, AnswerType.TEXT, AnswerType.MATH)
# Monaco's id for code in a language the handout doesn't name.
UNKNOWN_LANGUAGE = "plaintext"


@dataclass(frozen=True)
class DetectedQuestion:
    prompt: str
    answer_type: AnswerType
    language: str | None


@dataclass(frozen=True)
class DetectedAssignment:
    title: str
    instructions: str
    questions: list[DetectedQuestion] = field(default_factory=list)


class _Reply(BaseModel):
    title: str = ""
    instructions: str = ""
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
        title=parsed.title.strip(), instructions=parsed.instructions.strip(), questions=questions
    )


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
    return DetectedQuestion(prompt=prompt, answer_type=answer_type, language=language)
