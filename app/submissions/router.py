import uuid
from typing import Annotated

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    Form,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from sqlalchemy.orm import Session

from app.ai.summary import write_summary_later
from app.core.constants import RATE_LIMIT_FILE_UPLOAD, Role, Step
from app.core.database import get_db
from app.core.rate_limit import limiter
from app.core.security import CurrentUser, get_current_user, require_role
from app.submissions import files, service
from app.submissions.schemas import (
    AnswersSave,
    AttemptFinish,
    EvaluationSave,
    ExplanationSave,
    FileLinkOut,
    RevisionFinish,
    StudentAssignmentOut,
    SubmissionOut,
    SubmissionStart,
    UploadedFileOut,
)

router = APIRouter(prefix="/submissions", tags=["submissions"])
student_router = APIRouter(prefix="/student", tags=["student"])

DbSession = Annotated[Session, Depends(get_db)]
Student = Annotated[CurrentUser, Depends(require_role(Role.STUDENT))]
SignedIn = Annotated[CurrentUser, Depends(get_current_user)]


@router.post(
    "",
    response_model=SubmissionOut,
    status_code=status.HTTP_201_CREATED,
    responses={200: {"description": "The student already had a submission; it is returned."}},
)
def start_submission(
    body: SubmissionStart, response: Response, db: DbSession, student: Student
) -> SubmissionOut:
    submission, created = service.start_submission(db, student, body.assignment_id)
    if not created:
        response.status_code = status.HTTP_200_OK
    return submission


@router.get("/{submission_id}", response_model=SubmissionOut)
def get_submission(submission_id: uuid.UUID, db: DbSession, student: Student) -> SubmissionOut:
    return service.get_submission(db, student, submission_id)


@router.put("/{submission_id}/attempt/answers", response_model=SubmissionOut)
def save_attempt_answers(
    submission_id: uuid.UUID, body: AnswersSave, db: DbSession, student: Student
) -> SubmissionOut:
    return service.save_answers(db, student, submission_id, Step.ATTEMPT, body.answers)


@router.post("/{submission_id}/attempt", response_model=SubmissionOut)
def finish_attempt(
    submission_id: uuid.UUID, body: AttemptFinish, db: DbSession, student: Student
) -> SubmissionOut:
    return service.finish_attempt(db, student, submission_id, body)


@router.post("/{submission_id}/evaluation", response_model=SubmissionOut)
def save_evaluation(
    submission_id: uuid.UUID, body: EvaluationSave, db: DbSession, student: Student
) -> SubmissionOut:
    return service.save_evaluation(db, student, submission_id, body)


@router.put("/{submission_id}/revision/answers", response_model=SubmissionOut)
def save_revision_answers(
    submission_id: uuid.UUID, body: AnswersSave, db: DbSession, student: Student
) -> SubmissionOut:
    return service.save_answers(db, student, submission_id, Step.REVISE, body.answers)


@router.post("/{submission_id}/revision/start", response_model=SubmissionOut)
def start_revision(submission_id: uuid.UUID, db: DbSession, student: Student) -> SubmissionOut:
    """Go from the feedback straight to revising, when the evaluate step is off."""
    return service.start_revision(db, student, submission_id)


@router.post("/{submission_id}/revision", response_model=SubmissionOut)
def finish_revision(
    submission_id: uuid.UUID, db: DbSession, student: Student, body: RevisionFinish | None = None
) -> SubmissionOut:
    """Hand in the revision, with why each changed answer changed."""
    return service.finish_revision(db, student, submission_id, body or RevisionFinish())


@router.post("/{submission_id}/explanation", response_model=SubmissionOut)
def save_explanation(
    submission_id: uuid.UUID,
    body: ExplanationSave,
    background: BackgroundTasks,
    db: DbSession,
    student: Student,
) -> SubmissionOut:
    """Answer the follow-up questions and declare AI use, which submits the work. The
    reasoning summary for the professor is written afterwards, so submitting stays quick."""
    submission = service.save_explanation(db, student, submission_id, body)
    background.add_task(write_summary_later, submission.id)
    return submission


@router.post(
    "/{submission_id}/files", response_model=UploadedFileOut, status_code=status.HTTP_201_CREATED
)
@limiter.limit(RATE_LIMIT_FILE_UPLOAD)
def upload_answer_file(
    request: Request,
    submission_id: uuid.UUID,
    question_id: Annotated[uuid.UUID, Form()],
    file: UploadFile,
    db: DbSession,
    student: Student,
) -> UploadedFileOut:
    """Store a PDF, PNG or JPEG for a file question. Then list it in the saved answer."""
    return files.upload_answer_file(
        db, student, submission_id, question_id, file.file, file.filename
    )


@router.get("/{submission_id}/files/link", response_model=FileLinkOut)
def answer_file_link(
    submission_id: uuid.UUID,
    path: Annotated[str, Query(max_length=300)],
    db: DbSession,
    user: SignedIn,
) -> FileLinkOut:
    """A link to one of the submission's files, for its student or the course's professor."""
    return files.file_link(db, user, submission_id, path)


@student_router.get("/assignments", response_model=list[StudentAssignmentOut])
def list_my_assignments(db: DbSession, student: Student) -> list[StudentAssignmentOut]:
    return service.list_student_assignments(db, student)
