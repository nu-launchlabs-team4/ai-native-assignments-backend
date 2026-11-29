import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.core.constants import RATE_LIMIT_AI, Role
from app.core.database import get_db
from app.core.rate_limit import limiter
from app.core.security import CurrentUser, require_role
from app.review import service
from app.review.schemas import AssignmentSubmissionsOut, SubmissionReviewOut, SubmissionTrailOut

assignments_router = APIRouter(prefix="/assignments", tags=["review"])
submissions_router = APIRouter(prefix="/submissions", tags=["review"])

DbSession = Annotated[Session, Depends(get_db)]
Professor = Annotated[CurrentUser, Depends(require_role(Role.PROFESSOR))]


@assignments_router.get("/{assignment_id}/submissions", response_model=AssignmentSubmissionsOut)
def list_submissions(
    assignment_id: uuid.UUID, db: DbSession, professor: Professor
) -> AssignmentSubmissionsOut:
    """Every student's submission to one of the professor's assignments."""
    return service.list_submissions(db, professor, assignment_id)


@submissions_router.get("/{submission_id}/review", response_model=SubmissionReviewOut)
def get_review(
    submission_id: uuid.UUID, db: DbSession, professor: Professor
) -> SubmissionReviewOut:
    """One submission for its professor, with the reasoning summary once it's written."""
    return service.get_review(db, professor, submission_id)


@submissions_router.post("/{submission_id}/summary", response_model=SubmissionReviewOut)
@limiter.limit(RATE_LIMIT_AI)
def write_summary(
    request: Request, submission_id: uuid.UUID, db: DbSession, professor: Professor
) -> SubmissionReviewOut:
    """Write the reasoning summary again, such as when the model was down at submission."""
    return service.write_summary(db, professor, submission_id)


@submissions_router.get("/{submission_id}/trail", response_model=SubmissionTrailOut)
def get_trail(submission_id: uuid.UUID, db: DbSession, professor: Professor) -> SubmissionTrailOut:
    """Everything the student did, oldest first."""
    return service.get_trail(db, professor, submission_id)
