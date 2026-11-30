
"""Schemas for questions extracted from assignment PDFs."""

from pydantic import BaseModel, Field

from app.assignments.schemas import (
    MAX_QUESTIONS,
    QuestionCreate,
)


class PDFAssignmentExtraction(BaseModel):
    """Structured assignment content returned by the AI parser."""

    title: str = Field(min_length=1, max_length=200)
    instructions: str = Field(default="", max_length=20_000)
    questions: list[QuestionCreate] = Field(
        min_length=1,
        max_length=MAX_QUESTIONS,
    )
