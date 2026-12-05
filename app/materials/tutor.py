"""The tutor for course materials: explains a passage a student selected, grounded in the
course's own material. Unlike the assignment tutor it explains fully, but a second check keeps
it from solving the course's graded assignment questions. Each student's conversation is theirs.
"""

import logging
import uuid

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.llm import AIUnavailableError, LanguageModel, Turn, get_llm
from app.ai.service import KEEP_REPLY, load_prompt
from app.assignments.models import Assignment, Course
from app.assignments.service import _user_uuid
from app.core.constants import MAX_MATERIAL_CONTEXT_CHARS, MAX_MATERIAL_REPLY_TOKENS
from app.core.security import CurrentUser
from app.materials.models import CourseMaterial, MaterialChatMessage, MaterialTopic
from app.materials.schemas import MaterialChatHistoryOut, MaterialChatIn, MaterialChatMessageOut
from app.materials.service import get_readable_material

logger = logging.getLogger(__name__)

EMPTY_REPLY = "The AI tutor returned an empty response"
FALLBACK_REPLY = "Which part of this passage would you like to go through first?"


def send_message(
    db: Session, student: CurrentUser, material_id: uuid.UUID, body: MaterialChatIn
) -> MaterialChatMessage:
    """Ask the tutor about the material (and the quoted passage, if any) and save both sides."""
    material, course = get_readable_material(db, student, material_id)
    topic = _topic(material, body.topic_id)
    try:
        llm = get_llm()
    except AIUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc

    student_id = _user_uuid(student)
    previous = _messages(db, material.id, student_id)
    question = MaterialChatMessage(
        material_id=material.id,
        student_id=student_id,
        role="student",
        content=body.message,
        quote=body.quote or None,
        topic_id=topic.id if topic else None,
    )
    db.add(question)
    db.commit()

    turns = [_turn(message) for message in [*previous, question]]
    system = (
        f"{load_prompt('material_tutor')}\n\n{load_prompt('chat_format')}\n\n"
        f"{material_context(course, material, topic)}"
    )
    try:
        draft = llm.reply(system=system, turns=turns, max_tokens=MAX_MATERIAL_REPLY_TOKENS)
        if not draft.strip():
            raise AIUnavailableError(EMPTY_REPLY)
        graded = graded_questions(db, course.id)
        reply = review_reply(llm, draft, graded) if graded else draft
    except AIUnavailableError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc

    answer = MaterialChatMessage(
        material_id=material.id, student_id=student_id, role="assistant", content=reply
    )
    db.add(answer)
    db.commit()
    db.refresh(answer)
    logger.info("Material tutor replied material_id=%s quote=%s", material.id, bool(body.quote))
    return answer


def get_history(
    db: Session, student: CurrentUser, material_id: uuid.UUID
) -> MaterialChatHistoryOut:
    """The student's own conversation about the material, oldest first."""
    material, _ = get_readable_material(db, student, material_id)
    messages = _messages(db, material.id, _user_uuid(student))
    return MaterialChatHistoryOut(
        messages=[MaterialChatMessageOut.model_validate(message) for message in messages]
    )


def material_context(course: Course, material: CourseMaterial, topic: MaterialTopic | None) -> str:
    """What the tutor reads: the outline, then the topic the student is on in full, or (with no
    topic) as much of the whole material as fits."""
    outline = "\n".join(
        f"Topic {item.position}: {item.title}{_pages(item)}" for item in material.topics
    )
    parts = [f"Course: {course.title}", f"Material: {material.title}", f"Topics:\n{outline}"]
    if topic is not None:
        parts.append(
            f"The topic the student is reading, Topic {topic.position}: {topic.title}"
            f"{_pages(topic)}\n\n{topic.content}"
        )
        if topic.practice:
            practice = "\n".join(
                f"- Q: {entry['question']}\n  A: {entry['answer']}" for entry in topic.practice
            )
            parts.append(f"Its practice questions:\n{practice}")
    else:
        parts.append("The material:\n\n" + _whole_material(material))
    return "\n\n".join(parts)[:MAX_MATERIAL_CONTEXT_CHARS]


def graded_questions(db: Session, course_id: uuid.UUID) -> list[str]:
    """The prompts of the course's published assignment questions, for the review."""
    assignments = db.scalars(
        select(Assignment).where(
            Assignment.course_id == course_id, Assignment.published_at.is_not(None)
        )
    )
    return [
        f"{assignment.title}, Question {question.position}: {question.prompt}"
        for assignment in assignments
        for question in assignment.questions
    ]


def review_reply(llm: LanguageModel, reply: str, graded: list[str]) -> str:
    """Rewrite a reply into guidance if it solves one of the course's graded questions."""
    questions = "\n\n".join(f"- {question}" for question in graded)
    reviewed = llm.reply(
        system=f"{load_prompt('material_review')}\n\nGraded assignment questions:\n{questions}",
        turns=[Turn(role="user", content=f"Tutor reply to check:\n{reply}")],
        max_tokens=MAX_MATERIAL_REPLY_TOKENS,
    )
    # A fine reply goes out exactly as written, so the check never adds its own comments.
    if reviewed.strip().rstrip(".").upper() == KEEP_REPLY:
        return reply
    return reviewed.strip() or FALLBACK_REPLY


def _turn(message: MaterialChatMessage) -> Turn:
    if message.role == "assistant":
        return Turn(role="assistant", content=message.content)
    if message.quote:
        quoted = "\n".join(f"> {line}" for line in message.quote.splitlines())
        return Turn(
            role="user",
            content=f"I selected this passage from the material:\n\n{quoted}\n\n{message.content}",
        )
    return Turn(role="user", content=message.content)


def _messages(
    db: Session, material_id: uuid.UUID, student_id: uuid.UUID
) -> list[MaterialChatMessage]:
    return list(
        db.scalars(
            select(MaterialChatMessage)
            .where(
                MaterialChatMessage.material_id == material_id,
                MaterialChatMessage.student_id == student_id,
            )
            .order_by(MaterialChatMessage.created_at, MaterialChatMessage.id)
        )
    )


def _topic(material: CourseMaterial, topic_id: uuid.UUID | None) -> MaterialTopic | None:
    # A topic from another material is ignored: the tutor then reads the whole material.
    return next((item for item in material.topics if item.id == topic_id), None)


def _whole_material(material: CourseMaterial) -> str:
    text = ""
    for item in material.topics:
        section = f"## Topic {item.position}: {item.title}{_pages(item)}\n\n{item.content}\n\n"
        if len(text) + len(section) > MAX_MATERIAL_CONTEXT_CHARS:
            break
        text += section
    return text.strip()


def _pages(topic: MaterialTopic) -> str:
    if topic.page_start is None:
        return ""
    if topic.page_end in (None, topic.page_start):
        return f" (page {topic.page_start})"
    return f" (pages {topic.page_start}–{topic.page_end})"
