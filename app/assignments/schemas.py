"""Pydantic request and response schemas for assignments."""

import uuid
from datetime import UTC, datetime
from typing import Annotated, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from app.core.constants import (
    MAX_ASSIGNMENT_POINTS,
    MAX_LINK_LABEL_CHARS,
    MAX_LINKS_PER_QUESTION,
    MAX_PROJECT_FILES,
    MAX_PROJECT_PATH_CHARS,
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


def _in_utc(moment: datetime | None) -> datetime | None:
    """A stored time, in UTC, always with its zone: the test database (SQLite) drops it, and a
    browser would read a time without one as its own local time."""
    if moment is None:
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


# A time read back from the database, sent with its zone.
UtcDatetime = Annotated[datetime, AfterValidator(_in_utc)]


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


# A file path inside a code project: relative, with folders, such as jsontree/JsonNode.java.
# Names of letters, digits, - and _ joined by single dots, so no "..", leading / or dot.
PROJECT_PATH_PATTERN = (
    r"^[A-Za-z0-9_\-]+(?:\.[A-Za-z0-9_\-]+)*(?:/[A-Za-z0-9_\-]+(?:\.[A-Za-z0-9_\-]+)*)*$"
)


class StarterFile(BaseModel):
    """A file a code project starts with, such as an interface the assignment provides."""

    path: str = Field(min_length=1, max_length=MAX_PROJECT_PATH_CHARS, pattern=PROJECT_PATH_PATTERN)
    content: str = Field(default="", max_length=MAX_STARTER_CODE_CHARS)
    # Provided code the student mustn't change.
    read_only: bool = False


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
    # Code project questions only: the files students start with.
    starter_files: list[StarterFile] | None = Field(default=None, max_length=MAX_PROJECT_FILES)
    # How the professor grades this question. Optional; the tutor points feedback at it.
    rubric: list[RubricCriterion] | None = Field(default=None, max_length=MAX_RUBRIC_CRITERIA)

    @model_validator(mode="after")
    def check_language(self) -> Self:
        coded = self.answer_type in (AnswerType.CODE, AnswerType.CODE_PROJECT)
        if coded and self.language is None:
            raise ValueError("Code questions need a language, such as python")
        if not coded and self.language is not None:
            raise ValueError("Only code questions have a language")
        return self

    @model_validator(mode="after")
    def check_starter_files(self) -> Self:
        if self.starter_files is None:
            return self
        if self.answer_type != AnswerType.CODE_PROJECT:
            raise ValueError("Only code project questions have starter files")
        paths = [file.path for file in self.starter_files]
        if len(set(paths)) != len(paths):
            raise ValueError("Each starter file needs a different path")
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
    starter_files: list[StarterFile] | None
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
    # When it's due (with a time zone) and what it's worth. Both optional.
    due_at: AwareDatetime | None = None
    points: int | None = Field(default=None, ge=0, le=MAX_ASSIGNMENT_POINTS)
    # Whether students can run their Java and Python code projects' tests.
    test_runs_enabled: bool = False
    # Whether students can ask the tutor about the questions before their attempt.
    question_help: bool = True
    # Whether students say what they make of the tutor's feedback before revising.
    evaluate_step: bool = True
    # An earlier assignment in the same course that this one builds on.
    previous_assignment_id: uuid.UUID | None = None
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
    due_at: UtcDatetime | None
    points: int | None
    test_runs_enabled: bool
    question_help: bool
    evaluate_step: bool
    previous_assignment_id: uuid.UUID | None
    published_at: datetime | None
    created_at: datetime
    questions: list[QuestionOut]


class AssignmentListItem(AssignmentOut):
    """An assignment in its course's list, with how far its students have got."""

    in_progress_count: int = 0
    submitted_count: int = 0
