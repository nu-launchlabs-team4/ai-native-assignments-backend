import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.analytics import service
from app.analytics.schemas import AssignmentOverviewOut, AttentionOut, ClassInsightsOut
from app.core.constants import RATE_LIMIT_AI, Role
from app.core.database import get_db
from app.core.rate_limit import limiter
from app.core.security import CurrentUser, require_role

professor_router = APIRouter(prefix="/professor", tags=["analytics"])
assignments_router = APIRouter(prefix="/assignments", tags=["analytics"])
courses_router = APIRouter(prefix="/courses", tags=["analytics"])

DbSession = Annotated[Session, Depends(get_db)]
Professor = Annotated[CurrentUser, Depends(require_role(Role.PROFESSOR))]


@professor_router.get("/attention", response_model=AttentionOut)
def attention(db: DbSession, professor: Professor) -> AttentionOut:
    """What needs the professor across their courses, most urgent first."""
    return service.attention(db, professor)


@assignments_router.get("/{assignment_id}/overview", response_model=AssignmentOverviewOut)
def assignment_overview(
    assignment_id: uuid.UUID, db: DbSession, professor: Professor
) -> AssignmentOverviewOut:
    """How one of the professor's assignments is going."""
    return service.overview(db, professor, assignment_id)


# Insights may ask the model to group misconceptions, so they share the AI rate limit.
@assignments_router.get("/{assignment_id}/insights", response_model=ClassInsightsOut)
@limiter.limit(RATE_LIMIT_AI)
def assignment_insights(
    request: Request, assignment_id: uuid.UUID, db: DbSession, professor: Professor
) -> ClassInsightsOut:
    """What one assignment's students share: misconceptions, AI use, confidence."""
    return service.assignment_insights(db, professor, assignment_id)


@courses_router.get("/{course_id}/insights", response_model=ClassInsightsOut)
@limiter.limit(RATE_LIMIT_AI)
def course_insights(
    request: Request, course_id: uuid.UUID, db: DbSession, professor: Professor
) -> ClassInsightsOut:
    """What a course's students share across its assignments."""
    return service.course_insights(db, professor, course_id)
