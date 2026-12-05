"""Business logic for assignments. Routes call these functions and stay thin."""

import logging
import uuid
from datetime import UTC, datetime
from pathlib import PurePath
from typing import BinaryIO

from fastapi import HTTPException, status
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ai import pdf_questions
from app.ai.llm import AIUnavailableError
from app.assignments import pdf_text, storage
from app.assignments.join_codes import new_join_code, normalize_join_code
from app.assignments.models import Assignment, Course, Enrollment, Question
from app.assignments.schemas import (
    MAX_INSTRUCTIONS_CHARS,
    MAX_PROMPT_CHARS,
    MAX_QUESTIONS,
    AssignmentCreate,
    AssignmentFields,
    AssignmentListItem,
    AssignmentOut,
    AssignmentUpdate,
    CourseCreate,
    CourseOut,
    EnrollmentOut,
    JoinCourseIn,
    QuestionCreate,
)
from app.core.config import get_settings
from app.core.constants import MAX_PDF_MB, AnswerType, SubmissionStatus
from app.core.security import CurrentUser
from app.submissions.answers import parse_files
from app.submissions.models import StepEntry, Submission

logger = logging.getLogger(__name__)

COURSE_NOT_FOUND = "Course not found"
ASSIGNMENT_NOT_FOUND = "Assignment not found"
ALREADY_PUBLISHED = "This assignment is published, so it can't be changed"
NOT_A_PREVIOUS_ASSIGNMENT = "It can only build on another assignment in the same course"
UNKNOWN_JOIN_CODE = "No course has that code. Check it with your professor."
PDF_TOO_LARGE = f"PDF must be {MAX_PDF_MB} MB or smaller"
NOT_A_PDF = "File must be a PDF"
PDF_STORAGE_FAILED = "Could not store the PDF. Try again later."
NO_QUESTIONS_FOUND = "No questions were found in the PDF. Write the first question here."
DEFAULT_PDF_TITLE = "Assignment from PDF"
HTTP_UNPROCESSABLE = 422
MAX_TITLE_CHARS = 200
MAX_LANGUAGE_CHARS = 32

MAX_PDF_BYTES = MAX_PDF_MB * 1024 * 1024
# Every PDF file starts with these bytes, whatever its name or claimed content type says.
PDF_SIGNATURE = b"%PDF-"


def create_course(db: Session, professor: CurrentUser, body: CourseCreate) -> CourseOut:
    """Create a course owned by this professor, with a fresh join code."""
    course = Course(
        title=body.title, professor_id=_user_uuid(professor), join_code=unused_join_code(db)
    )
    db.add(course)
    db.commit()
    db.refresh(course)
    logger.info("Course created course_id=%s", course.id)
    return CourseOut.model_validate(course)


def list_courses(db: Session, professor: CurrentUser) -> list[CourseOut]:
    """List this professor's courses, oldest first, with how many students joined each."""
    student_count = (
        select(func.count(Enrollment.id))
        .where(Enrollment.course_id == Course.id)
        .correlate(Course)
        .scalar_subquery()
    )
    rows = db.execute(
        select(Course, student_count)
        .where(Course.professor_id == _user_uuid(professor))
        .order_by(Course.created_at, Course.id)
    )
    return [
        CourseOut.model_validate(course).model_copy(update={"student_count": count})
        for course, count in rows
    ]


def join_course(db: Session, student: CurrentUser, body: JoinCourseIn) -> EnrollmentOut:
    """Join a course by its code. Joining again returns the same enrollment."""
    course = db.scalar(select(Course).where(Course.join_code == normalize_join_code(body.code)))
    if course is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=UNKNOWN_JOIN_CODE)
    student_id = _user_uuid(student)
    enrollment = _find_enrollment(db, course.id, student_id)
    if enrollment is None:
        db.add(Enrollment(course_id=course.id, student_id=student_id))
        try:
            db.commit()
        except IntegrityError:
            # Two joins at once: the other request created it.
            db.rollback()
        enrollment = _find_enrollment(db, course.id, student_id)
        if enrollment is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="Couldn't join. Try again"
            )
        logger.info("Student joined course_id=%s", course.id)
    return EnrollmentOut(
        course_id=course.id, course_title=course.title, joined_at=enrollment.joined_at
    )


def create_assignment(db: Session, professor: CurrentUser, body: AssignmentCreate) -> AssignmentOut:
    """Create an assignment and its questions in one of this professor's courses."""
    course = _get_owned_course(db, professor, body.course_id)
    return _add_assignment(db, course, body)


def create_assignment_from_pdf(
    db: Session, professor: CurrentUser, course_id: uuid.UUID, file: BinaryIO, file_name: str | None
) -> AssignmentOut:
    """Read an assignment handout into a new draft: its title, instructions and questions,
    each with an answer type. The professor reviews the draft before publishing."""
    course = _get_owned_course(db, professor, course_id)
    content = _read_pdf(file)
    try:
        text = pdf_text.extract_text(content)
    except pdf_text.UnreadablePdfError as exc:
        raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=str(exc)) from exc
    try:
        # A scanned PDF has no text, so there's nothing for the model to read.
        detected = pdf_questions.detect_questions(text) if text else None
    except AIUnavailableError as exc:
        # Nothing is created, so trying again can't leave duplicate drafts.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc

    assignment_id = uuid.uuid4()
    path = f"assignments/{assignment_id}/{uuid.uuid4()}.pdf"
    try:
        storage.upload_pdf(path, content)
    except storage.StorageError as error:
        logger.error("PDF upload failed course_id=%s reason=%s", course.id, error)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail=PDF_STORAGE_FAILED
        ) from error
    body = _draft_from_pdf(course.id, detected, text, file_name)
    return _add_assignment(db, course, body, assignment_id=assignment_id, source_pdf=path)


def _draft_from_pdf(
    course_id: uuid.UUID,
    detected: pdf_questions.DetectedAssignment | None,
    text: str,
    file_name: str | None,
) -> AssignmentCreate:
    """The draft to create. Without detected questions it keeps the PDF's text as the
    instructions and has one question for the professor to write."""
    questions = [
        QuestionCreate(
            prompt=question.prompt[:MAX_PROMPT_CHARS],
            answer_type=question.answer_type,
            language=question.language[:MAX_LANGUAGE_CHARS] if question.language else None,
            link_labels=question.link_labels,
        )
        for question in (detected.questions if detected else [])[:MAX_QUESTIONS]
    ]
    instructions = detected.instructions if detected else ""
    if not questions:
        questions = [QuestionCreate(prompt=NO_QUESTIONS_FOUND, answer_type=AnswerType.TEXT)]
        instructions = instructions or text
    title = (detected.title if detected else "") or _title_from(file_name)
    timezone = get_settings().course_timezone
    return AssignmentCreate(
        course_id=course_id,
        title=title[:MAX_TITLE_CHARS],
        instructions=instructions[:MAX_INSTRUCTIONS_CHARS],
        due_at=pdf_questions.due_at(
            detected.due if detected else None, timezone, datetime.now(UTC)
        ),
        points=detected.points if detected else None,
        questions=questions,
    )


def _title_from(file_name: str | None) -> str:
    stem = PurePath(file_name or "").stem.replace("_", " ").replace("-", " ").strip()
    return stem or DEFAULT_PDF_TITLE


def _add_assignment(
    db: Session,
    course: Course,
    body: AssignmentCreate,
    *,
    assignment_id: uuid.UUID | None = None,
    source_pdf: str | None = None,
) -> AssignmentOut:
    assignment = Assignment(
        id=assignment_id or uuid.uuid4(),
        source_pdf=source_pdf,
        course_id=course.id,
        title=body.title,
        instructions=body.instructions,
        ai_policy=body.ai_policy,
        help_level=body.help_level,
        final_check=body.final_check,
        rubric_points_visible=body.rubric_points_visible,
        due_at=body.due_at.astimezone(UTC) if body.due_at else None,
        points=body.points,
        test_runs_enabled=body.test_runs_enabled,
        question_help=body.question_help,
        evaluate_step=body.evaluate_step,
        previous_assignment_id=_previous_assignment(db, course.id, body.previous_assignment_id),
        questions=_questions(body),
    )
    db.add(assignment)
    db.commit()
    db.refresh(assignment)
    logger.info("Assignment created assignment_id=%s", assignment.id)
    return AssignmentOut.model_validate(assignment)


def list_assignments(
    db: Session, professor: CurrentUser, course_id: uuid.UUID
) -> list[AssignmentListItem]:
    """List the assignments in one of this professor's courses, oldest first, with how many
    students are working on each and how many have submitted."""
    course = _get_owned_course(db, professor, course_id)
    assignments = db.scalars(
        select(Assignment)
        .where(Assignment.course_id == course.id)
        .order_by(Assignment.created_at, Assignment.id)
    )
    counts = _submission_counts(db, course.id)
    return [
        AssignmentListItem.model_validate(assignment).model_copy(
            update={
                "in_progress_count": counts.get((assignment.id, SubmissionStatus.IN_PROGRESS), 0),
                "submitted_count": counts.get((assignment.id, SubmissionStatus.SUBMITTED), 0),
            }
        )
        for assignment in assignments
    ]


def _submission_counts(
    db: Session, course_id: uuid.UUID
) -> dict[tuple[uuid.UUID, SubmissionStatus], int]:
    """How many submissions each assignment in the course has, by status, in one query."""
    rows = db.execute(
        select(Submission.assignment_id, Submission.status, func.count(Submission.id))
        .join(Assignment, Assignment.id == Submission.assignment_id)
        .where(Assignment.course_id == course_id)
        .group_by(Submission.assignment_id, Submission.status)
    )
    return {(assignment_id, state): total for assignment_id, state, total in rows}


def get_assignment(db: Session, professor: CurrentUser, assignment_id: uuid.UUID) -> AssignmentOut:
    """Get one of this professor's assignments with its questions in order."""
    return AssignmentOut.model_validate(_get_owned_assignment(db, professor, assignment_id))


def update_assignment(
    db: Session, professor: CurrentUser, assignment_id: uuid.UUID, body: AssignmentUpdate
) -> AssignmentOut:
    """Save a draft's edits. The questions replace the old list, in the order given."""
    assignment = _get_owned_assignment(db, professor, assignment_id)
    _require_draft(assignment)
    assignment.title = body.title
    assignment.instructions = body.instructions
    assignment.ai_policy = body.ai_policy
    assignment.help_level = body.help_level
    assignment.final_check = body.final_check
    assignment.rubric_points_visible = body.rubric_points_visible
    assignment.due_at = body.due_at.astimezone(UTC) if body.due_at else None
    assignment.points = body.points
    assignment.test_runs_enabled = body.test_runs_enabled
    assignment.question_help = body.question_help
    assignment.evaluate_step = body.evaluate_step
    assignment.previous_assignment_id = _previous_assignment(
        db, assignment.course_id, body.previous_assignment_id, assignment.id
    )
    # Positions are unique per assignment, so the old questions go before the new ones
    # arrive. Drafts have no submissions, so no student answers point at them.
    assignment.questions.clear()
    db.flush()
    assignment.questions.extend(_questions(body))
    db.commit()
    db.refresh(assignment)
    logger.info("Assignment updated assignment_id=%s", assignment.id)
    return AssignmentOut.model_validate(assignment)


def publish_assignment(
    db: Session, professor: CurrentUser, assignment_id: uuid.UUID
) -> AssignmentOut:
    """Publish a draft so students can start it. It can't be edited after this."""
    assignment = _get_owned_assignment(db, professor, assignment_id)
    _require_draft(assignment)
    assignment.published_at = datetime.now(UTC)
    db.commit()
    db.refresh(assignment)
    logger.info("Assignment published assignment_id=%s", assignment.id)
    return AssignmentOut.model_validate(assignment)


def _questions(body: AssignmentFields) -> list[Question]:
    return [
        build_question(position, question)
        for position, question in enumerate(body.questions, start=1)
    ]


def build_question(position: int, question: QuestionCreate) -> Question:
    """A question as the professor wrote it. Also used by the demo seed script."""
    return Question(
        position=position,
        prompt=question.prompt,
        answer_type=question.answer_type,
        language=question.language,
        starter_code=question.starter_code,
        answer_options=_answer_options(question),
        rubric=[criterion.model_dump() for criterion in question.rubric]
        if question.rubric
        else None,
    )


def _previous_assignment(
    db: Session,
    course_id: uuid.UUID,
    previous_id: uuid.UUID | None,
    this_id: uuid.UUID | None = None,
) -> uuid.UUID | None:
    """Check that the assignment built on is another one in the same course."""
    if previous_id is None:
        return None
    previous = db.scalar(
        select(Assignment.id).where(Assignment.id == previous_id, Assignment.course_id == course_id)
    )
    if previous is None or previous_id == this_id:
        raise HTTPException(status_code=422, detail=NOT_A_PREVIOUS_ASSIGNMENT)
    return previous_id


def _answer_options(question: QuestionCreate) -> dict[str, object] | None:
    """The settings that depend on the answer type, or None when there are none."""
    if question.link_labels is not None:
        return {"link_labels": question.link_labels}
    if question.starter_files is not None:
        return {"starter_files": [file.model_dump() for file in question.starter_files]}
    return None


def upload_assignment_pdf(
    db: Session, professor: CurrentUser, assignment_id: uuid.UUID, file: BinaryIO
) -> AssignmentOut:
    """Store a PDF for one of this professor's assignments and record where it is."""
    assignment = _get_owned_assignment(db, professor, assignment_id)
    _require_draft(assignment)
    content = _read_pdf(file)

    # A new name per upload, so a replaced PDF never overwrites the old file mid-read.
    path = f"assignments/{assignment.id}/{uuid.uuid4()}.pdf"
    try:
        storage.upload_pdf(path, content)
    except storage.StorageError as error:
        logger.error("PDF upload failed assignment_id=%s reason=%s", assignment.id, error)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail=PDF_STORAGE_FAILED
        ) from error

    assignment.source_pdf = path
    db.commit()
    db.refresh(assignment)
    logger.info("Assignment PDF uploaded assignment_id=%s", assignment.id)
    return AssignmentOut.model_validate(assignment)


def _read_pdf(file: BinaryIO) -> bytes:
    # Read one byte past the limit, so an oversized file is caught without loading all of it.
    content = file.read(MAX_PDF_BYTES + 1)
    if len(content) > MAX_PDF_BYTES:
        raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail=PDF_TOO_LARGE)
    if not content.startswith(PDF_SIGNATURE):
        raise HTTPException(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail=NOT_A_PDF)
    return content


def delete_assignment(db: Session, professor: CurrentUser, assignment_id: uuid.UUID) -> None:
    """Delete one of this professor's assignments with every student's work on it, and its files.

    The database removes the questions, submissions, answers, chats, sessions and test runs with
    it. An assignment that built on this one keeps working, without it.
    """
    assignment = _get_owned_assignment(db, professor, assignment_id)
    pdfs = [assignment.source_pdf] if assignment.source_pdf else []
    answer_files = _answer_file_paths(db, assignment)
    db.execute(delete(Assignment).where(Assignment.id == assignment.id))
    db.commit()
    logger.info("Assignment deleted assignment_id=%s", assignment_id)

    settings = get_settings()
    _remove_files(settings.supabase_pdf_bucket, pdfs, assignment_id)
    _remove_files(settings.supabase_files_bucket, answer_files, assignment_id)


def _answer_file_paths(db: Session, assignment: Assignment) -> list[str]:
    """The stored files the students' file answers list, attempt and revision alike."""
    file_questions = [q.id for q in assignment.questions if q.answer_type == AnswerType.FILE]
    if not file_questions:
        return []
    contents = db.scalars(
        select(StepEntry.content).where(StepEntry.question_id.in_(file_questions))
    )
    return sorted({f["path"] for content in contents for f in parse_files(content) if f["path"]})


def _remove_files(bucket: str, paths: list[str], assignment_id: uuid.UUID) -> None:
    # The assignment is already gone, so a storage hiccup only leaves files nobody can reach.
    if not paths:
        return
    try:
        storage.remove(bucket, paths)
    except storage.StorageError as error:
        logger.warning(
            "Files left after deleting assignment_id=%s count=%d: %s",
            assignment_id,
            len(paths),
            error,
        )


def _get_owned_assignment(
    db: Session, professor: CurrentUser, assignment_id: uuid.UUID
) -> Assignment:
    # Another professor's assignment is a 404, not a 403, so ids can't be probed.
    assignment = db.scalar(
        select(Assignment)
        .join(Course)
        .where(Assignment.id == assignment_id, Course.professor_id == _user_uuid(professor))
    )
    if assignment is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ASSIGNMENT_NOT_FOUND)
    return assignment


def _require_draft(assignment: Assignment) -> None:
    # Students may already be working on a published assignment, so it stays as it is.
    if assignment.published_at is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=ALREADY_PUBLISHED)


def unused_join_code(db: Session) -> str:
    """A join code no course has yet. Also used by the demo seed script."""
    # About 500 billion codes, so a clash is rare; the unique constraint is the backstop.
    while True:
        code = new_join_code()
        if db.scalar(select(Course.id).where(Course.join_code == code)) is None:
            return code


def _find_enrollment(db: Session, course_id: uuid.UUID, student_id: uuid.UUID) -> Enrollment | None:
    return db.scalar(
        select(Enrollment).where(
            Enrollment.course_id == course_id, Enrollment.student_id == student_id
        )
    )


def _get_owned_course(db: Session, professor: CurrentUser, course_id: uuid.UUID) -> Course:
    # Another professor's course is a 404, not a 403, so ids can't be probed.
    course = db.scalar(
        select(Course).where(Course.id == course_id, Course.professor_id == _user_uuid(professor))
    )
    if course is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=COURSE_NOT_FOUND)
    return course


def _user_uuid(user: CurrentUser) -> uuid.UUID:
    # Supabase Auth user ids are UUIDs; CurrentUser keeps them as strings.
    return uuid.UUID(user.id)
