"""Request and response schemas for AI chat."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ChatRequest(BaseModel):
    """A student message sent to the AI tutor."""

    message: str = Field(min_length=1, max_length=4000)


class FeedbackLocation(BaseModel):
    """Where a tutor reply points in the student's code: a code question, lines (1-based,
    inclusive), and a short note on what to look at, never the fix. `file` names the file in a
    code project answer."""

    question_id: uuid.UUID
    start_line: int
    end_line: int
    note: str
    file: str | None = None


class ChatResponse(BaseModel):
    """The AI tutor reply and its stored message ID."""

    message_id: uuid.UUID
    reply: str
    # Where the reply points in the student's code, for the editor's highlights.
    locations: list[FeedbackLocation] = []


class ChatMessageOut(BaseModel):
    """One saved message: the student's, or the tutor's reply."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    role: Literal["student", "assistant"]
    content: str
    created_at: datetime
    locations: list[FeedbackLocation] = []

    @field_validator("locations", mode="before")
    @classmethod
    def none_is_empty(cls, value: object) -> object:
        # Stored as null when a reply points nowhere, and on every student message.
        return [] if value is None else value


class InterviewQuestionsOut(BaseModel):
    """Step 5's follow-up questions, written from the student's own work."""

    questions: list[str]


class ChatHistoryOut(BaseModel):
    """A submission's conversation with the AI tutor, oldest first."""

    messages: list[ChatMessageOut]
