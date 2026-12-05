"""Course materials: uploading a lecture PDF, reviewing its topics, publishing them, and
letting enrolled students read them. Routes call these functions and stay thin."""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import PurePath
from typing import BinaryIO

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.assignments import pdf_text, storage
from app.assignments.models import Course, Enrollment
from app.assignments.service import (
    HTTP_UNPROCESSABLE,
    PDF_STORAGE_FAILED,
    _get_owned_course,
    _read_pdf,
    _user_uuid,
)
from app.core.config import get_settings
from app.core.constants import (
    FILE_LINK_SECONDS,
    MATERIAL_MAX_PAGES,
    MATERIAL_STALE_MINUTES,
    MaterialStatus,
    Role,
)
from app.core.security import CurrentUser
from app.materials import processing
from app.materials.models import CourseMaterial, MaterialTopic
from app.materials.schemas import (
    MaterialListItem,
    MaterialOut,
    MaterialUpdate,
    PdfLinkOut,
    StudentCourseOut,
    TopicOut,
)

logger = logging.getLogger(__name__)

MATERIAL_NOT_FOUND = "Material not found"
COURSE_NOT_FOUND = "Course not found"
NOT_READY = "This material is still being read, or reading it failed, so it can't be changed yet"
NOTHING_TO_PUBLISH = "Add at least one topic before publishing"
NOT_FAILED = "Only a material whose reading failed can be tried again"
STALE = "Reading this PDF stopped before it finished. Try again."
DEFAULT_TITLE = "Course material"
MAX_TITLE_CHARS = 200


def create_material(
    db: Session, professor: CurrentUser, course_id: uuid.UUID, file: BinaryIO, file_name: str | None
) -> tuple[MaterialOut, bytes]:
    """Store a lecture PDF as a new draft material, ready to be read into topics.

    The PDF is checked here (size, type, readable, has text), so a bad file is refused at once
    rather than failing later. Returns the material and the PDF, for the background reading.
    """
    course = _get_owned_course(db, professor, course_id)
    content = _read_pdf(file)
    try:
        pages = pdf_text.extract_pages(content, MATERIAL_MAX_PAGES)
    except pdf_text.UnreadablePdfError as exc:
        raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=str(exc)) from exc
    if not any(pages):
        raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=processing.NO_TEXT)

    material_id = uuid.uuid4()
    path = f"materials/{material_id}/{uuid.uuid4()}.pdf"
    try:
        storage.upload_pdf(path, content)
    except storage.StorageError as error:
        logger.error("Material PDF upload failed course_id=%s reason=%s", course.id, error)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail=PDF_STORAGE_FAILED
        ) from error

    material = CourseMaterial(
        id=material_id,
        course_id=course.id,
        title=_title_from(file_name),
        source_pdf=path,
        pages_total=len(pages),
    )
    processing.start_processing(material)
    db.add(material)
    db.commit()
    db.refresh(material)
    logger.info("Material created material_id=%s course_id=%s", material.id, course.id)
    return _material_out(material, course.title), content


def list_materials(db: Session, user: CurrentUser, course_id: uuid.UUID) -> list[MaterialListItem]:
    """A course's materials, newest first: all of them for its professor, the published ones
    for an enrolled student."""
    if user.role == Role.PROFESSOR:
        course = _get_owned_course(db, user, course_id)
        query = select(CourseMaterial).where(CourseMaterial.course_id == course.id)
    else:
        if not _is_enrolled(db, course_id, _user_uuid(user)):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=COURSE_NOT_FOUND)
        query = select(CourseMaterial).where(
            CourseMaterial.course_id == course_id, CourseMaterial.published_at.is_not(None)
        )
    materials = list(db.scalars(query.order_by(CourseMaterial.created_at.desc())))
    for material in materials:
        _settle_stale(db, material)
    counts = _topic_counts(db, [material.id for material in materials])
    return [_list_item(material, counts.get(material.id, 0)) for material in materials]


def get_material(db: Session, user: CurrentUser, material_id: uuid.UUID) -> MaterialOut:
    material, course = _get_readable(db, user, material_id)
    return _material_out(material, course.title)


def update_material(
    db: Session, professor: CurrentUser, material_id: uuid.UUID, body: MaterialUpdate
) -> MaterialOut:
    """Save the professor's edits: the title and every topic, in the order given."""
    material, course = _get_owned(db, professor, material_id)
    if material.status != MaterialStatus.READY:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=NOT_READY)
    material.title = body.title
    # Clear first, so the new positions don't clash with the old ones in the same flush.
    material.topics.clear()
    db.flush()
    material.topics = [
        MaterialTopic(
            position=position,
            title=topic.title,
            content=topic.content,
            page_start=topic.page_start,
            page_end=topic.page_end,
            practice=[entry.model_dump() for entry in topic.practice],
        )
        for position, topic in enumerate(body.topics, start=1)
    ]
    db.commit()
    db.refresh(material)
    return _material_out(material, course.title)


def publish_material(db: Session, professor: CurrentUser, material_id: uuid.UUID) -> MaterialOut:
    """Let the course's students read the material."""
    material, course = _get_owned(db, professor, material_id)
    if material.status != MaterialStatus.READY:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=NOT_READY)
    if not material.topics:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=NOTHING_TO_PUBLISH)
    if material.published_at is None:
        material.published_at = datetime.now(UTC)
        db.commit()
        db.refresh(material)
        logger.info("Material published material_id=%s", material.id)
    return _material_out(material, course.title)


def retry_material(db: Session, professor: CurrentUser, material_id: uuid.UUID) -> MaterialOut:
    """Read a material again after its reading failed. The background job does the reading."""
    material, course = _get_owned(db, professor, material_id)
    if material.status != MaterialStatus.FAILED:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=NOT_FAILED)
    processing.start_processing(material)
    db.commit()
    db.refresh(material)
    return _material_out(material, course.title)


def delete_material(db: Session, professor: CurrentUser, material_id: uuid.UUID) -> None:
    """Delete the material, its topics, students' questions about it, and its PDF."""
    material, _ = _get_owned(db, professor, material_id)
    path = material.source_pdf
    db.delete(material)
    db.commit()
    try:
        storage.remove(get_settings().supabase_pdf_bucket, [path])
    except storage.StorageError as error:
        # The material is already gone, so a storage hiccup only leaves a file nobody can reach.
        logger.warning("PDF left after deleting material_id=%s: %s", material_id, error)


def pdf_link(db: Session, user: CurrentUser, material_id: uuid.UUID) -> PdfLinkOut:
    """A short-lived link to the original PDF, for whoever can read the material."""
    material, _ = _get_readable(db, user, material_id)
    url = storage.signed_url(
        get_settings().supabase_pdf_bucket, material.source_pdf, FILE_LINK_SECONDS
    )
    return PdfLinkOut(url=url)


def list_student_courses(db: Session, student: CurrentUser) -> list[StudentCourseOut]:
    """The courses the student is in, by title, with how many materials are published in each."""
    student_id = _user_uuid(student)
    courses = list(
        db.scalars(
            select(Course)
            .join(Enrollment, Enrollment.course_id == Course.id)
            .where(Enrollment.student_id == student_id)
            .order_by(Course.title)
        )
    )
    published = dict(
        db.execute(
            select(CourseMaterial.course_id, func.count())
            .where(
                CourseMaterial.course_id.in_([course.id for course in courses]),
                CourseMaterial.published_at.is_not(None),
            )
            .group_by(CourseMaterial.course_id)
        ).all()
    )
    return [
        StudentCourseOut(
            id=course.id, title=course.title, material_count=published.get(course.id, 0)
        )
        for course in courses
    ]


def get_readable_material(
    db: Session, user: CurrentUser, material_id: uuid.UUID
) -> tuple[CourseMaterial, Course]:
    """The material and its course, if this user may read it (for the tutor); else 404."""
    return _get_readable(db, user, material_id)


def _get_readable(
    db: Session, user: CurrentUser, material_id: uuid.UUID
) -> tuple[CourseMaterial, Course]:
    # A professor reads their own materials, drafts included; a student reads the published
    # materials of a course they're in. Anything else is a 404, so ids can't be probed.
    if user.role == Role.PROFESSOR:
        return _get_owned(db, user, material_id)
    row = db.execute(
        select(CourseMaterial, Course)
        .join(Course, Course.id == CourseMaterial.course_id)
        .join(Enrollment, Enrollment.course_id == Course.id)
        .where(
            CourseMaterial.id == material_id,
            CourseMaterial.published_at.is_not(None),
            Enrollment.student_id == _user_uuid(user),
        )
    ).first()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=MATERIAL_NOT_FOUND)
    return row[0], row[1]


def _get_owned(
    db: Session, professor: CurrentUser, material_id: uuid.UUID
) -> tuple[CourseMaterial, Course]:
    row = db.execute(
        select(CourseMaterial, Course)
        .join(Course, Course.id == CourseMaterial.course_id)
        .where(CourseMaterial.id == material_id, Course.professor_id == _user_uuid(professor))
    ).first()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=MATERIAL_NOT_FOUND)
    material, course = row[0], row[1]
    _settle_stale(db, material)
    return material, course


def _settle_stale(db: Session, material: CourseMaterial) -> None:
    # A run cut off by a restart would say "processing" forever; after a while it's failed,
    # so the professor can try again.
    if material.status != MaterialStatus.PROCESSING:
        return
    started = material.processing_started_at
    if started.tzinfo is None:
        started = started.replace(tzinfo=UTC)
    if datetime.now(UTC) - started > timedelta(minutes=MATERIAL_STALE_MINUTES):
        material.status = MaterialStatus.FAILED
        material.error = STALE
        db.commit()


def _is_enrolled(db: Session, course_id: uuid.UUID, student_id: uuid.UUID) -> bool:
    return (
        db.scalar(
            select(Enrollment.id).where(
                Enrollment.course_id == course_id, Enrollment.student_id == student_id
            )
        )
        is not None
    )


def _topic_counts(db: Session, material_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
    if not material_ids:
        return {}
    rows = db.execute(
        select(MaterialTopic.material_id, func.count())
        .where(MaterialTopic.material_id.in_(material_ids))
        .group_by(MaterialTopic.material_id)
    ).all()
    return {material_id: count for material_id, count in rows}


def _list_item(material: CourseMaterial, topic_count: int) -> MaterialListItem:
    return MaterialListItem(
        id=material.id,
        course_id=material.course_id,
        title=material.title,
        status=material.status,
        error=material.error,
        pages_total=material.pages_total,
        pages_done=material.pages_done,
        topic_count=topic_count,
        published_at=material.published_at,
        created_at=material.created_at,
    )


def _material_out(material: CourseMaterial, course_title: str) -> MaterialOut:
    item = _list_item(material, len(material.topics))
    return MaterialOut(
        **item.model_dump(),
        course_title=course_title,
        topics=[TopicOut.model_validate(topic) for topic in material.topics],
    )


def _title_from(file_name: str | None) -> str:
    stem = PurePath(file_name or "").stem.replace("_", " ").replace("-", " ").strip()
    return (stem or DEFAULT_TITLE)[:MAX_TITLE_CHARS]
