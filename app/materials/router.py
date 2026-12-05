import uuid
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Request, UploadFile, status
from sqlalchemy.orm import Session

from app.core.constants import RATE_LIMIT_AI, RATE_LIMIT_PDF_UPLOAD, Role
from app.core.database import get_db
from app.core.rate_limit import limiter
from app.core.security import CurrentUser, get_current_user, require_role
from app.materials import service, tutor
from app.materials.processing import process_later
from app.materials.schemas import (
    MaterialChatHistoryOut,
    MaterialChatIn,
    MaterialChatOut,
    MaterialListItem,
    MaterialOut,
    MaterialUpdate,
    PdfLinkOut,
    StudentCourseOut,
)

router = APIRouter(prefix="/materials", tags=["materials"])
# A course's materials hang off the course; the student's course list off /student.
course_materials_router = APIRouter(prefix="/courses", tags=["materials"])
student_courses_router = APIRouter(prefix="/student", tags=["materials"])

DbSession = Annotated[Session, Depends(get_db)]
Professor = Annotated[CurrentUser, Depends(require_role(Role.PROFESSOR))]
Student = Annotated[CurrentUser, Depends(require_role(Role.STUDENT))]
# Professors and students both read materials; the service decides what each may see.
Reader = Annotated[CurrentUser, Depends(get_current_user)]


@course_materials_router.post(
    "/{course_id}/materials", response_model=MaterialOut, status_code=status.HTTP_202_ACCEPTED
)
@limiter.limit(RATE_LIMIT_PDF_UPLOAD)
def upload_material(
    request: Request,
    course_id: uuid.UUID,
    file: UploadFile,
    background: BackgroundTasks,
    db: DbSession,
    professor: Professor,
) -> MaterialOut:
    """Upload a lecture PDF. It's read into topics in the background: poll the material until
    its status is ready (or failed)."""
    material, content = service.create_material(db, professor, course_id, file.file, file.filename)
    background.add_task(process_later, material.id, content)
    return material


@course_materials_router.get("/{course_id}/materials", response_model=list[MaterialListItem])
def list_materials(course_id: uuid.UUID, db: DbSession, user: Reader) -> list[MaterialListItem]:
    return service.list_materials(db, user, course_id)


@router.get("/{material_id}", response_model=MaterialOut)
def get_material(material_id: uuid.UUID, db: DbSession, user: Reader) -> MaterialOut:
    return service.get_material(db, user, material_id)


@router.patch("/{material_id}", response_model=MaterialOut)
def update_material(
    material_id: uuid.UUID, body: MaterialUpdate, db: DbSession, professor: Professor
) -> MaterialOut:
    return service.update_material(db, professor, material_id, body)


@router.post("/{material_id}/publish", response_model=MaterialOut)
def publish_material(material_id: uuid.UUID, db: DbSession, professor: Professor) -> MaterialOut:
    return service.publish_material(db, professor, material_id)


@router.post("/{material_id}/retry", response_model=MaterialOut, status_code=202)
def retry_material(
    material_id: uuid.UUID, background: BackgroundTasks, db: DbSession, professor: Professor
) -> MaterialOut:
    """Read a material again after its reading failed, in the background."""
    material = service.retry_material(db, professor, material_id)
    background.add_task(process_later, material.id)
    return material


@router.delete("/{material_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_material(material_id: uuid.UUID, db: DbSession, professor: Professor) -> None:
    """Delete the material, its topics, students' questions about it and its PDF."""
    service.delete_material(db, professor, material_id)


@router.get("/{material_id}/pdf-link", response_model=PdfLinkOut)
def material_pdf_link(material_id: uuid.UUID, db: DbSession, user: Reader) -> PdfLinkOut:
    return service.pdf_link(db, user, material_id)


@student_courses_router.get("/courses", response_model=list[StudentCourseOut])
def list_student_courses(db: DbSession, student: Student) -> list[StudentCourseOut]:
    return service.list_student_courses(db, student)


@router.get("/{material_id}/chat", response_model=MaterialChatHistoryOut)
def material_chat_history(
    material_id: uuid.UUID, db: DbSession, student: Student
) -> MaterialChatHistoryOut:
    """The student's own conversation with the tutor about this material."""
    return tutor.get_history(db, student, material_id)


@router.post("/{material_id}/chat", response_model=MaterialChatOut)
@limiter.limit(RATE_LIMIT_AI)
def ask_about_material(
    request: Request, material_id: uuid.UUID, body: MaterialChatIn, db: DbSession, student: Student
) -> MaterialChatOut:
    """Ask the tutor about the material, optionally about a passage the student selected."""
    reply = tutor.send_message(db, student, material_id, body)
    return MaterialChatOut(message_id=reply.id, reply=reply.content)
