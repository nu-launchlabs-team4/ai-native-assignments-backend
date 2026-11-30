from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """App settings, read from environment variables or .env."""

    # hide_input_in_errors keeps secrets like DATABASE_URL out of startup error logs.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    database_url: str
    supabase_url: str
    supabase_publishable_key: str
    # Server-only key that can write to Storage. Optional so the app starts without it.
    supabase_service_role_key: str | None = None
    supabase_pdf_bucket: str = "assignment-pdfs"
    # Private bucket for files students attach to their answers (diagrams, PDFs, screenshots).
    supabase_files_bucket: str = "submission-files"
    # Which model the AI features use (app/ai/llm.py): claude_code while developing
    # (local only), anthropic with the API key for staging and the showcase, fake offline.
    ai_provider: Literal["claude_code", "anthropic", "fake"] = "claude_code"
    anthropic_api_key: str | None = None
    # From `claude setup-token`: logs the Claude Code CLI in inside Docker. A secret.
    claude_code_oauth_token: str | None = None
    # Where uploaded files go: supabase (Storage, with SUPABASE_SERVICE_ROLE_KEY) or local (a
    # folder on this machine, for local testing and a laptop demo; refused unless ENV=local).
    storage_backend: Literal["supabase", "local"] = "supabase"
    local_storage_dir: str = "local-storage"
    # The API's own address, which links to locally stored files point at.
    public_api_url: str = "http://localhost:8010"
    # The courses' time zone: a due date read from a PDF without one is in this zone.
    course_timezone: str = "America/New_York"
    # Where students' tests run (app/test_runs/runner.py): e2b, a hosted sandbox with
    # E2B_API_KEY, or fake, canned results for tests and working offline.
    test_runner: Literal["e2b", "fake"] = "e2b"
    e2b_api_key: str | None = None
    # The sandbox template with Java, JUnit, Python and pytest (app/test_runs/sandbox_template.py).
    e2b_template: str = "ai-native-test-runner"
    allowed_origins: str = "http://localhost:3000"  # comma-separated
    # Emails that become professors when they sign up or log in. Comma-separated.
    professor_emails: str = ""
    env: str = "local"

    @property
    def allowed_origins_list(self) -> list[str]:
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]

    @property
    def professor_emails_set(self) -> set[str]:
        return {e.strip().lower() for e in self.professor_emails.split(",") if e.strip()}

    @property
    def cookie_secure(self) -> bool:
        """Session cookies need HTTPS everywhere except a local http:// setup."""
        return self.env != "local"


@lru_cache
def get_settings() -> Settings:
    return Settings()
