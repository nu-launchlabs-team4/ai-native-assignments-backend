import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.orm import Session

from app.core.constants import RATE_LIMIT_TEST_RUN, Role
from app.core.database import get_db
from app.core.rate_limit import limiter
from app.core.security import CurrentUser, get_current_user, require_role
from app.test_runs import service
from app.test_runs.schemas import RunTestsIn, TestRunOut

router = APIRouter(prefix="/submissions", tags=["test runs"])

DbSession = Annotated[Session, Depends(get_db)]
Student = Annotated[CurrentUser, Depends(require_role(Role.STUDENT))]
SignedIn = Annotated[CurrentUser, Depends(get_current_user)]


@router.post(
    "/{submission_id}/test-runs",
    response_model=TestRunOut,
    status_code=status.HTTP_201_CREATED,
)
@limiter.limit(RATE_LIMIT_TEST_RUN)
def run_tests(
    request: Request,
    submission_id: uuid.UUID,
    body: RunTestsIn,
    db: DbSession,
    student: Student,
) -> TestRunOut:
    """Run a saved code project's tests in a sandbox. Save the answer first."""
    return service.run_tests(db, student, submission_id, body.question_id)


@router.get("/{submission_id}/test-runs", response_model=list[TestRunOut])
def list_test_runs(submission_id: uuid.UUID, db: DbSession, user: SignedIn) -> list[TestRunOut]:
    """The submission's test runs, newest first, for its student or the course's professor."""
    return service.list_test_runs(db, user, submission_id)
