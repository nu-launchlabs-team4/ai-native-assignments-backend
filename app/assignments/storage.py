"""Stores files in Supabase Storage and signs links to them. Knows nothing about users or
assignments: callers choose the bucket and path and check who may see a file."""

import httpx

from app.core.config import get_settings

UPLOAD_TIMEOUT_SECONDS = 30


class StorageError(Exception):
    """The file could not be stored, or no link could be made to it."""


def upload(bucket: str, path: str, content: bytes, content_type: str) -> None:
    """Store a file at the path in the bucket."""
    settings = get_settings()
    url = f"{settings.supabase_url}/storage/v1/object/{bucket}/{path}"
    headers = {**_auth_headers(), "Content-Type": content_type}
    try:
        response = httpx.post(url, content=content, headers=headers, timeout=UPLOAD_TIMEOUT_SECONDS)
        response.raise_for_status()
    except httpx.HTTPError as error:
        raise StorageError(f"Upload failed: {type(error).__name__}") from error


def upload_pdf(path: str, content: bytes) -> None:
    """Upload a PDF to the assignment PDF bucket at the given path."""
    upload(get_settings().supabase_pdf_bucket, path, content, "application/pdf")


def signed_url(bucket: str, path: str, expires_in_seconds: int) -> str:
    """A link that opens the private file for a limited time."""
    settings = get_settings()
    url = f"{settings.supabase_url}/storage/v1/object/sign/{bucket}/{path}"
    try:
        response = httpx.post(
            url,
            json={"expiresIn": expires_in_seconds},
            headers=_auth_headers(),
            timeout=UPLOAD_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        signed_path = str(response.json()["signedURL"])
    except (httpx.HTTPError, KeyError, ValueError) as error:
        raise StorageError(f"Signing failed: {type(error).__name__}") from error
    return f"{settings.supabase_url}/storage/v1{signed_path}"


def _auth_headers() -> dict[str, str]:
    key = get_settings().supabase_service_role_key
    if not key:
        raise StorageError("SUPABASE_SERVICE_ROLE_KEY is not set")
    headers = {"apikey": key}
    # A legacy service_role key is a JWT and also goes in Authorization. The newer
    # sb_secret_ keys aren't JWTs and only go in apikey.
    if not key.startswith("sb_"):
        headers["Authorization"] = f"Bearer {key}"
    return headers
