"""Pydantic request and response schemas for assignments."""

import uuid
from datetime import datetime
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.core.constants import (
    MAX_LINK_LABEL_CHARS,
    MAX_LINKS_PER_QUESTION,
    MAX_RUBRIC_CRITERIA,
    MAX_RUBRIC_DESCRIPTION_CHARS,
    MAX_RUBRIC_POINTS,
    MAX_RUBRIC_TITLE_CHARS,
    AIPolicy,
    AnswerType,
    FinalCheck,
    HelpLevel,
)

MAX_QUESTIONS = 100
# Caps for text the PDF parser fills in automatically, so one huge PDF can't bloat a row.
MAX_PROMPT_CHARS = 10_000
MAX_STARTER_CODE_CHARS = 50_000
MAX_INSTRUCTIONS_CHARS = 20_000


class CourseCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class CourseOut(BaseModel):
    """A course as its professor sees it, with the code students join with."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    join_code: str
    student_count: int = 0
    created_at: datetime


class JoinCourseIn(BaseModel):
    # Generous: students may type spaces or leave out the dash (see normalize_join_code).
    code: str = Field(min_length=4, max_length=32)


class EnrollmentOut(BaseModel):
    """The course a student joined. It never includes the join code."""

    course_id: uuid.UUID
    course_title: str
    joined_at: datetime


# A link's label, trimmed: "Deployed app".
LinkLabel = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_LINK_LABEL_CHARS)
]


class RubricCriterion(BaseModel):
    """One thing the professor grades, such as "Precedence graph correct", and its points."""

    title: str = Field(min_length=1, max_length=MAX_RUBRIC_TITLE_CHARS)
    description: str = Field(default="", max_length=MAX_RUBRIC_DESCRIPTION_CHARS)
    points: int = Field(ge=0, le=MAX_RUBRIC_POINTS)


class RubricCriterionOut(BaseModel):
    title: str
    description: str
    # None when the professor doesn't show points to students.
    points: int | None


class QuestionCreate(BaseModel):
    prompt: str = Field(min_length=1, max_length=MAX_PROMPT_CHARS)
    answer_type: AnswerType
    language: str | None = Field(default=None, min_length=1, max_length=32)
    starter_code: str | None = Field(default=None, max_length=MAX_STARTER_CODE_CHARS)
    # Link questions only: what each link is, such as "Deployed app" and "Source repository".
    link_labels: list[LinkLabel] | None = Field(default=None, max_length=MAX_LINKS_PER_QUESTION)
    # How the professor grades this question. Optional; the tutor points feedback at it.
    rubric: list[RubricCriterion] | None = Field(default=None, max_length=MAX_RUBRIC_CRITERIA)

    @model_validator(mode="after")
    def check_language(self) -> Self:
        if self.answer_type == AnswerType.CODE and self.language is None:
            raise ValueError("Code questions need a language, such as python")
        if self.answer_type != AnswerType.CODE and self.language is not None:
            raise ValueError("Only code questions have a language")
        return self

    @model_validator(mode="after")
    def check_link_labels(self) -> Self:
        if self.answer_type != AnswerType.LINK:
            if self.link_labels is not None:
                raise ValueError("Only link questions have link labels")
            return self
        if not self.link_labels:
            raise ValueError("Link questions need at least one link label, such as Deployed app")
        if len({label.casefold() for label in self.link_labels}) != len(self.link_labels):
            raise ValueError("Each link label must be different")
        return self


class QuestionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    position: int
    prompt: str
    answer_type: AnswerType
    language: str | None
    starter_code: str | None
    link_labels: list[str] | None
    rubric: list[RubricCriterionOut] | None


class AssignmentFields(BaseModel):
    """What a professor sets on an assignment, when creating it or editing a draft."""

    title: str = Field(min_length=1, max_length=200)
    instructions: str = Field(default="", max_length=MAX_INSTRUCTIONS_CHARS)
    ai_policy: AIPolicy = AIPolicy.PERMITTED
    help_level: HelpLevel = HelpLevel.HINTS
    final_check: FinalCheck = FinalCheck.AI_INTERVIEW
    # Whether students see each rubric criterion's points, or only the criteria.
    rubric_points_visible: bool = False
    # Questions are saved in the order given here.
    questions: list[QuestionCreate] = Field(min_length=1, max_length=MAX_QUESTIONS)


class AssignmentCreate(AssignmentFields):
    course_id: uuid.UUID


class AssignmentUpdate(AssignmentFields):
    """PATCH /assignments/{id}: every field, with the questions replacing the old list in order."""


class AssignmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    course_id: uuid.UUID
    title: str
    instructions: str
    source_pdf: str | None
    ai_policy: AIPolicy
    help_level: HelpLevel
    final_check: FinalCheck
    rubric_points_visible: bool
    published_at: datetime | None
    created_at: datetime
    questions: list[QuestionOut]
