"""Turn a course material's PDF into topics with practice questions, in the background.

A lecture deck is too long for one model reply, so its pages are read in chunks, one model
call each, with the progress saved after every chunk so the professor's page can show it.
"""

import logging
import re
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime

from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from app.ai.llm import AIUnavailableError, LanguageModel, Turn, get_llm
from app.ai.service import load_prompt
from app.assignments import pdf_text, storage
from app.core.config import get_settings
from app.core.constants import (
    MATERIAL_MAX_PAGES,
    MATERIAL_PAGES_PER_CHUNK,
    MAX_MATERIAL_TOPIC_CHARS,
    MAX_MATERIAL_TOPICS,
    MAX_PRACTICE_CHARS,
    MAX_PRACTICE_PER_TOPIC,
    MaterialStatus,
)
from app.core.database import SessionLocal
from app.materials.models import CourseMaterial, MaterialTopic

logger = logging.getLogger(__name__)

MAX_TOPICS_TOKENS = 8000
# A reply that isn't the JSON asked for gets one more try.
ATTEMPTS = 2
JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)
MAX_TITLE_CHARS = 200

NO_TEXT = "This PDF has no selectable text (it may be a scan). Upload a PDF with text in it."
NOT_READ = "The AI couldn't turn this PDF into topics. Try again."
AI_UNAVAILABLE = "The AI is unavailable right now. Try again in a few minutes."
STORED_PDF_UNREADABLE = "The stored PDF couldn't be read. Try again, or upload it again."

# Where the background job gets its database session. Tests point it at their database.
open_session: Callable[[], AbstractContextManager[Session]] = SessionLocal


@dataclass(frozen=True)
class DetectedTopic:
    title: str
    content: str
    page_start: int | None
    page_end: int | None
    practice: list[dict[str, str]] = field(default_factory=list)


class _Practice(BaseModel):
    question: str = ""
    answer: str = ""


class _Topic(BaseModel):
    title: str = ""
    content: str = ""
    page_start: int | None = None
    page_end: int | None = None
    practice: list[_Practice] = []


class _Reply(BaseModel):
    topics: list[_Topic] = []


class UnreadableReplyError(Exception):
    """The model's reply stayed unreadable after every attempt."""


def chunks(page_count: int, size: int = MATERIAL_PAGES_PER_CHUNK) -> list[tuple[int, int]]:
    """The 0-based [start, end) page ranges to read, in order."""
    return [(start, min(start + size, page_count)) for start in range(0, page_count, size)]


def parse_topics(reply: str, first_page: int, last_page: int) -> list[DetectedTopic] | None:
    """The topics in the model's reply, made safe, or None if the reply isn't the JSON asked for.

    Topics without text are dropped, page numbers outside the chunk are left out, and practice
    questions without both a question and an answer are dropped.
    """
    match = JSON_OBJECT.search(reply)
    if match is None:
        return None
    try:
        parsed = _Reply.model_validate_json(match.group())
    except ValidationError:
        return None
    topics: list[DetectedTopic] = []
    for item in parsed.topics:
        content = item.content.strip()[:MAX_MATERIAL_TOPIC_CHARS]
        if not content:
            continue
        start = _page(item.page_start, first_page, last_page)
        end = _page(item.page_end, first_page, last_page) or start
        if start and end and end < start:
            start, end = end, start
        practice = [
            {
                "question": entry.question.strip()[:MAX_PRACTICE_CHARS],
                "answer": entry.answer.strip()[:MAX_PRACTICE_CHARS],
            }
            for entry in item.practice
            if entry.question.strip() and entry.answer.strip()
        ][:MAX_PRACTICE_PER_TOPIC]
        title = item.title.strip()[:MAX_TITLE_CHARS] or _pages_title(start, end, first_page)
        topics.append(DetectedTopic(title, content, start, end, practice))
    return topics


def read_chunk(llm: LanguageModel, pages: list[str], first_page: int) -> list[DetectedTopic]:
    """The topics in a chunk of pages (first_page is 1-based). Pages without text are skipped."""
    marked = [
        f"--- Page {first_page + index} ---\n{text}" for index, text in enumerate(pages) if text
    ]
    if not marked:
        return []
    last_page = first_page + len(pages) - 1
    system = f"{load_prompt('material_topics')}\n\nThe pages:\n\n" + "\n\n".join(marked)
    for _ in range(ATTEMPTS):
        reply = llm.reply(
            system=system,
            turns=[Turn(role="user", content="Turn these pages into topics as JSON.")],
            max_tokens=MAX_TOPICS_TOKENS,
        )
        topics = parse_topics(reply, first_page, last_page)
        if topics is not None:
            return topics
    raise UnreadableReplyError


def process_material(db: Session, material: CourseMaterial, content: bytes | None = None) -> None:
    """Read the material's PDF into topics and save them, marking it ready.

    Raises on failure (the model unavailable, an unreadable PDF or reply); the caller marks
    the material failed. content is the PDF just uploaded; a retry reads it from storage.
    """
    if content is None:
        content = storage.download(get_settings().supabase_pdf_bucket, material.source_pdf)
    pages = pdf_text.extract_pages(content, MATERIAL_MAX_PAGES)
    if not any(pages):
        raise pdf_text.UnreadablePdfError(NO_TEXT)
    material.pages_total = len(pages)
    material.pages_done = 0
    db.commit()

    llm = get_llm()
    detected: list[DetectedTopic] = []
    for start, end in chunks(len(pages)):
        detected.extend(read_chunk(llm, pages[start:end], first_page=start + 1))
        material.pages_done = end
        db.commit()
    if not detected:
        raise UnreadableReplyError

    material.topics = [
        MaterialTopic(
            position=position,
            title=topic.title,
            content=topic.content,
            page_start=topic.page_start,
            page_end=topic.page_end,
            practice=topic.practice,
        )
        for position, topic in enumerate(detected[:MAX_MATERIAL_TOPICS], start=1)
    ]
    material.status = MaterialStatus.READY
    material.error = None
    db.commit()
    logger.info("Material processed material_id=%s topics=%d", material.id, len(material.topics))


def process_later(material_id: uuid.UUID, content: bytes | None = None) -> None:
    """Process the material after the response is sent. Never raises: a failure is saved on
    the material, in words the professor can act on, and they can try again."""
    with open_session() as db:
        material = db.get(CourseMaterial, material_id)
        if material is None or material.status != MaterialStatus.PROCESSING:
            return
        try:
            process_material(db, material, content)
        # Every failure is saved on the material for the professor, never raised.
        except Exception as exc:
            db.rollback()
            _fail(db, material, _reason(exc))
            if not isinstance(exc, AIUnavailableError | UnreadableReplyError):
                logger.exception("Material processing failed material_id=%s", material_id)


def start_processing(material: CourseMaterial) -> None:
    """Reset a material for a new processing run."""
    material.status = MaterialStatus.PROCESSING
    material.error = None
    material.pages_done = 0
    material.processing_started_at = datetime.now(UTC)


def _reason(exc: Exception) -> str:
    if isinstance(exc, AIUnavailableError):
        return AI_UNAVAILABLE
    if isinstance(exc, pdf_text.UnreadablePdfError):
        return str(exc)
    if isinstance(exc, storage.StorageError):
        return STORED_PDF_UNREADABLE
    return NOT_READ


def _fail(db: Session, material: CourseMaterial, reason: str) -> None:
    material.status = MaterialStatus.FAILED
    material.error = reason
    db.commit()
    logger.warning("Material processing failed material_id=%s: %s", material.id, reason)


def _page(value: int | None, first_page: int, last_page: int) -> int | None:
    return value if value is not None and first_page <= value <= last_page else None


def _pages_title(start: int | None, end: int | None, first_page: int) -> str:
    start = start or first_page
    return f"Page {start}" if not end or end == start else f"Pages {start}–{end}"
