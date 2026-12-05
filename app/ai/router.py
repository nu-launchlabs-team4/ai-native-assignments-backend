"""API routes for the AI tutor's chat and the follow-up interview."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.orm import Session

from app.ai import service
from app.ai.schemas import ChatHistoryOut, ChatRequest, ChatResponse, InterviewQuestionsOut
from app.core.constants import RATE_LIMIT_AI, Role
from app.core.database import get_db
from app.core.rate_limit import limiter
from app.core.security import CurrentUser, require_role

router = APIRouter(prefix="/ai", tags=["ai"])
# Routes that read as part of a submission, such as step 5's questions.
submission_ai_router = APIRouter(prefix="/submissions", tags=["ai"])

DbSession = Annotated[Session, Depends(get_db)]
Student = Annotated[CurrentUser, Depends(require_role(Role.STUDENT))]


@router.get("/submissions/{submission_id}/chat", response_model=ChatHistoryOut)
def chat_history(submission_id: uuid.UUID, db: DbSession, student: Student) -> ChatHistoryOut:
    """The conversation so far, so the tutor panel can show it after a reload."""
    return service.get_history(db, student, submission_id)


@router.post(
    "/submissions/{submission_id}/chat",
    response_model=ChatResponse,
    status_code=status.HTTP_200_OK,
)
@limiter.limit(RATE_LIMIT_AI)
def chat(
    request: Request,
    submission_id: uuid.UUID,
    body: ChatRequest,
    db: DbSession,
    student: Student,
) -> ChatResponse:
    """Send a message to the AI tutor for the student's submission."""
    saved_message = service.send_message(
        db=db,
        student=student,
        submission_id=submission_id,
        message=body.message,
    )
    return ChatResponse(
        message_id=saved_message.id,
        reply=saved_message.content,
        locations=saved_message.locations or [],
    )


@router.post("/submissions/{submission_id}/feedback", response_model=ChatResponse)
@limiter.limit(RATE_LIMIT_AI)
def first_feedback(
    request: Request, submission_id: uuid.UUID, db: DbSession, student: Student
) -> ChatResponse:
    """The tutor's first feedback on the attempt, right after it's handed in. Asking again
    returns the same reply."""
    saved_message = service.first_feedback(db, student, submission_id)
    return ChatResponse(
        message_id=saved_message.id,
        reply=saved_message.content,
        locations=saved_message.locations or [],
    )


@submission_ai_router.get(
    "/{submission_id}/interview-questions", response_model=InterviewQuestionsOut
)
@limiter.limit(RATE_LIMIT_AI)
def interview_questions(
    request: Request, submission_id: uuid.UUID, db: DbSession, student: Student
) -> InterviewQuestionsOut:
    """Step 5's three follow-up questions, written once from the student's own work."""
    return service.get_interview_questions(db, student, submission_id)
