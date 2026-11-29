"""Files students attach to file answers: uploading them, and signed links to read them.

A file is stored first (upload_answer_file), then listed in the answer, which the normal
answer save checks. Files live in a private bucket under <submission>/<question>/.
"""

import logging
import uuid
from typing import BinaryIO

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.assignments import storage
from app.assignments.models import Assignment, Course
from app.core.config import get_settings
from app.core.constants import (
    FILE_LINK_SECONDS,
    MAX_FILE_NAME_CHARS,
    MAX_PDF_MB,
    AnswerType,
    Role,
    Step,
)
from app.core.security import CurrentUser
from app.submissions.answers import files_folder
from app.submissions.models import Submission
from app.submissions.schemas import FileLinkOut, UploadedFileOut

logger = logging.getLogger(__name__)

MAX_FILE_BYTES = MAX_PDF_MB * 1024 * 1024
SUBMISSION_NOT_FOUND = "Submission not found"
NOT_A_FILE_QUESTION = "That question doesn't take files"
NOT_EDITABLE = "Files can only be attached while the attempt or the revision is open"
TOO_LARGE = f"A file must be {MAX_PDF_MB} MB or smaller"
WRONG_KIND = "Attach a PDF, PNG or JPEG file"
STORE_FAILED = "Couldn't store the file. Try again later."
FILE_NOT_FOUND = "File not found"

# The first bytes of each kind of file we accept, whatever its name says.
_SIGNATURES: tuple[tuple[bytes, str, str], ...] = (
    (b"%PDF-", "application/pdf", "pdf"),
    (b"\x89PNG\r\n\x1a\n", "image/png", "png"),
    (b"\xff\xd8\xff", "image/jpeg", "jpg"),
)


def upload_answer_file(
    db: Session,
    student: CurrentUser,
    submission_id: uuid.UUID,
    question_id: uuid.UUID,
    file: BinaryIO,
    filename: str | None,
) -> UploadedFileOut:
    """Store a file for one of the student's file questions. The answer lists it afterwards."""
    submission = db.scalar(
        select(Submission).where(
            Submission.id == submission_id, Submission.student_id == uuid.UUID(student.id)
        )
    )
    if submission is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=SUBMISSION_NOT_FOUND)
    question = next((q for q in submission.assignment.questions if q.id == question_id), None)
    if question is None or question.answer_type != AnswerType.FILE:
        raise HTTPException(status_code=422, detail=NOT_A_FILE_QUESTION)
    if submission.current_step not in (Step.ATTEMPT, Step.REVISE) or submission.submitted_at:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=NOT_EDITABLE)

    # Read one byte past the limit, so an oversized file is caught without loading all of it.
    content = file.read(MAX_FILE_BYTES + 1)
    if len(content) > MAX_FILE_BYTES:
        raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail=TOO_LARGE)
    kind = next((k for k in _SIGNATURES if content.startswith(k[0])), None)
    if kind is None:
        raise HTTPException(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail=WRONG_KIND)
    _, content_type, extension = kind

    # A new name per upload, never the student's own, so names can't clash or traverse.
    path = f"{files_folder(submission.id, question.id)}{uuid.uuid4()}.{extension}"
    try:
        storage.upload(get_settings().supabase_files_bucket, path, content, content_type)
    except storage.StorageError as error:
        logger.error("Answer file upload failed submission_id=%s reason=%s", submission.id, error)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=STORE_FAILED) from error
    logger.info("Answer file uploaded submission_id=%s question_id=%s", submission.id, question.id)
    name = (filename or f"file.{extension}").strip()[:MAX_FILE_NAME_CHARS] or f"file.{extension}"
    return UploadedFileOut(path=path, name=name, content_type=content_type, size=len(content))


def file_link(db: Session, user: CurrentUser, submission_id: uuid.UUID, path: str) -> FileLinkOut:
    """A short-lived link to one of a submission's files, for its student or their professor."""
    submission = _visible_submission(db, user, submission_id)
    if not path.startswith(f"{submission.id}/") or ".." in path:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=FILE_NOT_FOUND)
    try:
        url = storage.signed_url(get_settings().supabase_files_bucket, path, FILE_LINK_SECONDS)
    except storage.StorageError as error:
        logger.error("Answer file link failed submission_id=%s reason=%s", submission.id, error)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=STORE_FAILED) from error
    return FileLinkOut(url=url, expires_in=FILE_LINK_SECONDS)


def _visible_submission(db: Session, user: CurrentUser, submission_id: uuid.UUID) -> Submission:
    # The student who owns it, or the professor of its course. Anyone else gets a 404.
    query = select(Submission).where(Submission.id == submission_id)
    if user.role == Role.PROFESSOR:
        query = (
            query.join(Assignment, Assignment.id == Submission.assignment_id)
            .join(Course, Course.id == Assignment.course_id)
            .where(Course.professor_id == uuid.UUID(user.id))
        )
    else:
        query = query.where(Submission.student_id == uuid.UUID(user.id))
    submission = db.scalar(query)
    if submission is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=SUBMISSION_NOT_FOUND)
    return submission
