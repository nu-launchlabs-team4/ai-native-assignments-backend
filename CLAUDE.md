# CLAUDE.md

## Project

Backend API for **AI-Native Assignments**. Professors turn programming assignments into a five-step flow: attempt, feedback, evaluate, revise, explain. Students work through the steps with an AI tutor that helps without giving away the answer. Professors then review each student's reasoning trail.

## Stack

- Python 3.12, FastAPI, SQLAlchemy 2, psycopg 3, pydantic-settings, slowapi
- Supabase Postgres through the Session pooler (no local database) and Supabase Auth
- Docker Compose. The API is on host port **8010**, because 8000 is used by another project.
- pytest for tests, ruff for linting and formatting

## Layout

```
app/
  core/
    config.py       Settings (pydantic-settings, from .env) and get_settings()
    constants.py    Enums and fixed values shared across features
    database.py     engine, SessionLocal, Base, get_db
    security.py     get_current_user, require_role(role)
    rate_limit.py   slowapi Limiter
    middleware.py   request ID, request logging, exception handlers
  users/            users and auth (/auth routes, Supabase calls, session cookies)
  assignments/      courses and assignments
  submissions/      submissions and step entries
  ai/               AI tutor chat and generation; llm.py picks the model (AI_PROVIDER)
  sessions/         work sessions and activity events
  review/           the professor's review: submissions list, summary and trail (read-only)
  analytics/        the professor's analytics: attention list, assignment overview, class insights
  materials/        course materials: a lecture PDF read into topics with practice questions in the
                    background (processing.py), reviewed and published by the professor, read by
                    enrolled students
  test_runs/        running a code project's tests in an E2B sandbox; runner.py picks it (TEST_RUNNER)
  main.py           builds the app, adds middleware, includes routers, /health
tests/
```

Each feature folder has:
- `router.py`: an APIRouter with a prefix and tag
- `schemas.py`: Pydantic models
- `service.py`: the logic
- `models.py`: SQLAlchemy models, which subclass `app.core.database.Base`

A feature owns its own models.

## Settings and constants

- Settings live in `app/core/config.py`. Read them with `get_settings()`, never `os.environ`. Every new setting also goes in `.env.example` with a placeholder value.
- Shared fixed values live in `app/core/constants.py`:
  - Enums: Step, AIPolicy, HelpLevel, FinalCheck, ReviewPriority, Role
  - Values: `MAX_PDF_MB` and the rate limits

  Use these instead of string literals.

## Middleware and rate limits

- **Request ID:** reuses the incoming `X-Request-ID` or creates one, and returns it on every response.
- **Logging:** logs the method, path, status and duration in ms. It never logs request or response bodies, query strings or secrets.
- **Errors:** every error response has the shape `{"error": {"code", "message", "request_id"}}`. This covers HTTP errors, validation errors (422), rate limits (429) and unhandled errors (500). A 500 response never includes a stack trace.
- **Rate limits:** slowapi keys on the user id when the request is authenticated, else on the client IP.
  - The default limit is `RATE_LIMIT_DEFAULT` (60/minute).
  - Use `@limiter.limit(RATE_LIMIT_AI)` on AI routes, `@limiter.limit(RATE_LIMIT_PDF_UPLOAD)` on PDF upload and `@limiter.limit(RATE_LIMIT_FILE_UPLOAD)` on answer files and `@limiter.limit(RATE_LIMIT_TEST_RUN)` on test runs. A route with `@limiter.limit` must take `request: Request`.
- **Files:** Supabase Storage through `app/assignments/storage.py` (`upload`, `signed_url`), with `SUPABASE_SERVICE_ROLE_KEY`. Both buckets are private: assignment PDFs (`SUPABASE_PDF_BUCKET`) and answer files (`SUPABASE_FILES_BUCKET`, under `<submission>/<question>/`). Check a file's kind by its first bytes, never its name, and give people signed links, never public ones.
- **Auth:** `/auth/signup`, `/auth/login`, `/auth/refresh`, `/auth/logout`, `/auth/me`, `/auth/forgot-password`, `/auth/reset-password` and `/auth/resend-confirmation` (in `app/users`). The backend calls Supabase Auth over REST (`app/users/supabase_auth.py`) and puts the tokens in httpOnly, SameSite=Lax cookies (`access_token`, `refresh_token`), never in a response body.
  - `get_current_user` reads the `access_token` cookie, verifies it with Supabase's public keys (ES256 through JWKS, so there's no JWT secret), and loads the role from the `users` table. No cookie or a bad token gives 401; an expired one gives 401 "Session expired", and the frontend then calls `/auth/refresh`.
  - Password reset: `/auth/forgot-password` always answers 204, so it never reveals whether an account exists. `/auth/resend-confirmation` (the sign-up confirmation email again) works the same way. The reset email links to the frontend's `/reset-password?token_hash=…` (set in Supabase's Reset Password email template), and `/auth/reset-password` swaps that one-time code for a session, sets the new password and the cookies.
  - Roles: emails in `PROFESSOR_EMAILS` become professors on sign-up or log-in; everyone else is a student. A role is never taken from the token or the request.
  - Protect routes with `Depends(get_current_user)` or `Depends(require_role(Role.PROFESSOR))`. Feature tests use the `login_as` fixture instead of real tokens.

## Commands

```bash
docker compose up --build -d                  # API on http://localhost:8010
docker compose run --rm api ruff check . --fix
docker compose run --rm api ruff format .
docker compose run --rm api pytest
```

## Rules

- Routes stay thin. Logic goes in `service.py`.
- Use Pydantic schemas for request and response bodies. Don't return ORM objects or raw dicts from feature routes.
- Use type hints everywhere.
- Every route gets a test. Mock the database and the LLM so tests run without Supabase or API keys.
- Never commit secrets, and never print, cat or log `.env`. This repo is public.
- AI features call the model only through `get_llm()` in `app/ai/llm.py`. `AI_PROVIDER=claude_code` (the default) uses your own Claude Code login with every tool off, for local development only; `anthropic` uses `ANTHROPIC_API_KEY` for staging and the showcase; `fake` gives canned replies (the tests use it). See the `ai-feature` skill.
- Students' code never runs in the API process. Tests run only through `get_runner()` in `app/test_runs/runner.py`: `e2b` (a fresh sandbox per run, internet off) or `fake` (the tests use it). See `docs/test-runner.md`.
- The AI never returns full solutions, and it never produces cheating scores. Review priority is always `routine`, `worth_reviewing` or `needs_conversation`, with reasons.
- Keep PRs small, with one feature each.
- Branch names follow `type/issue-number-short-name`, where `type` is `feature`, `fix`, `chore` or `docs`. For example, `feature/10-ai-chat`. Never commit to `main`. See the `git-workflow` skill.

## Skills

Team skills live in `.claude/skills/`. Use the one that matches the task.

| Skill | When it applies |
|---|---|
| `setup-project` | A teammate is setting up the backend for the first time, or local setup breaks (port busy, "Field required", 503 from /health). |
| `clean-code` | Writing or changing any Python in this repo. |
| `git-workflow` | Creating a branch, committing, or opening or merging a PR. |
| `new-endpoint` | Adding or changing an API route. |
| `ai-feature` | Any code that calls the LLM or touches `app/ai`. |
| `review-pr` | Reviewing a teammate's pull request. |
| `ship-pr` | Only when someone types `/ship-pr`. It checks, commits, pushes and opens the PR. |
