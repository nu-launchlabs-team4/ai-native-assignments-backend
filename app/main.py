import logging
from typing import Annotated

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi.middleware import SlowAPIMiddleware
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.ai.router import router as ai_router
from app.ai.router import submission_ai_router
from app.analytics.router import assignments_router as analytics_assignments_router
from app.analytics.router import courses_router as analytics_courses_router
from app.analytics.router import professor_router
from app.assignments.router import courses_router, local_files_router
from app.assignments.router import router as assignments_router
from app.core.config import get_settings
from app.core.database import get_db
from app.core.middleware import (
    REQUEST_ID_HEADER,
    LoggingMiddleware,
    RequestIDMiddleware,
    register_exception_handlers,
)
from app.core.rate_limit import limiter
from app.materials.router import course_materials_router, student_courses_router
from app.materials.router import router as materials_router
from app.review.router import assignments_router as review_assignments_router
from app.review.router import submissions_router as review_submissions_router
from app.sessions.router import router as sessions_router
from app.sessions.router import submission_sessions_router
from app.submissions.router import router as submissions_router
from app.submissions.router import student_router
from app.test_runs.router import router as test_runs_router
from app.users.router import auth_router
from app.users.router import router as users_router

logging.basicConfig(level=logging.INFO)
# httpx logs every outgoing request's full URL at INFO; keep only its warnings.
logging.getLogger("httpx").setLevel(logging.WARNING)

settings = get_settings()

app = FastAPI(title="AI-Native Assignments API")
app.state.limiter = limiter

# The last middleware added runs first: CORS -> request ID -> logging -> rate limit.
app.add_middleware(SlowAPIMiddleware)
app.add_middleware(LoggingMiddleware)
app.add_middleware(RequestIDMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=[REQUEST_ID_HEADER],
)

register_exception_handlers(app)

for router in (
    auth_router,
    users_router,
    courses_router,
    local_files_router,
    assignments_router,
    submissions_router,
    student_router,
    ai_router,
    submission_ai_router,
    sessions_router,
    submission_sessions_router,
    test_runs_router,
    review_assignments_router,
    review_submissions_router,
    professor_router,
    analytics_assignments_router,
    analytics_courses_router,
    course_materials_router,
    materials_router,
    student_courses_router,
):
    app.include_router(router)


@app.get("/health", response_model=None)
def health(db: Annotated[Session, Depends(get_db)]) -> dict[str, str] | JSONResponse:
    try:
        db.execute(text("select 1"))
    except Exception:
        return JSONResponse(status_code=503, content={"status": "error", "db": "unreachable"})
    return {"status": "ok", "db": "connected"}
