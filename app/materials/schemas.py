"""Request and response shapes for course materials. The frontend's materials types match."""

import uuid
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.assignments.schemas import UtcDatetime
from app.core.constants import (
    MAX_MATERIAL_TOPIC_CHARS,
    MAX_MATERIAL_TOPICS,
    MAX_PRACTICE_CHARS,
    MAX_PRACTICE_PER_TOPIC,
    MAX_QUOTE_CHARS,
    MaterialStatus,
)

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
PracticeText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_PRACTICE_CHARS)
]


class PracticeQuestion(BaseModel):
    """A question a student can check themselves with, and its short answer."""

    question: PracticeText
    answer: PracticeText


class TopicIn(BaseModel):
    """One topic as the professor saves it."""

    title: Title
    content: Annotated[str, StringConstraints(max_length=MAX_MATERIAL_TOPIC_CHARS)]
    page_start: int | None = Field(default=None, ge=1)
    page_end: int | None = Field(default=None, ge=1)
    practice: list[PracticeQuestion] = Field(default=[], max_length=MAX_PRACTICE_PER_TOPIC)


class MaterialUpdate(BaseModel):
    """The professor's edits: the title and the whole list of topics, in order."""

    title: Title
    topics: list[TopicIn] = Field(min_length=1, max_length=MAX_MATERIAL_TOPICS)


class TopicOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    position: int
    title: str
    content: str
    page_start: int | None
    page_end: int | None
    practice: list[PracticeQuestion]


class MaterialListItem(BaseModel):
    id: uuid.UUID
    course_id: uuid.UUID
    title: str
    status: MaterialStatus
    error: str | None
    pages_total: int
    pages_done: int
    topic_count: int
    published_at: UtcDatetime | None
    created_at: UtcDatetime


class MaterialOut(MaterialListItem):
    """A material with its topics. Topics stay empty until processing finishes."""

    course_title: str
    topics: list[TopicOut]


class PdfLinkOut(BaseModel):
    """A short-lived link to the original PDF."""

    url: str


class StudentCourseOut(BaseModel):
    """A course the student is in, with how many materials are published in it."""

    id: uuid.UUID
    title: str
    material_count: int


class MaterialChatIn(BaseModel):
    """A student's question, with the passage they selected (quote) and its topic, if any."""

    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    quote: (
        Annotated[str, StringConstraints(strip_whitespace=True, max_length=MAX_QUOTE_CHARS)] | None
    ) = None
    topic_id: uuid.UUID | None = None


class MaterialChatOut(BaseModel):
    """The tutor's reply and its stored message id."""

    message_id: uuid.UUID
    reply: str


class MaterialChatMessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    role: str
    content: str
    quote: str | None
    topic_id: uuid.UUID | None
    created_at: UtcDatetime


class MaterialChatHistoryOut(BaseModel):
    """The student's own conversation about the material, oldest first."""

    messages: list[MaterialChatMessageOut]
