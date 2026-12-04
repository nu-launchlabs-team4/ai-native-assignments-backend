"""Stores files and signs links to them. Knows nothing about users or assignments: callers
choose the bucket and path and check who may see a file.

STORAGE_BACKEND picks where files go: Supabase Storage (the default), or a local folder for
testing and a laptop demo, served by the API with signed links that expire just the same.
"""

import hashlib
import hmac
import secrets
import time
from pathlib import Path
from urllib.parse import quote, urlencode

import httpx

from app.core.config import get_settings

UPLOAD_TIMEOUT_SECONDS = 30
REMOVE_BATCH = 1000
LOCAL_ENV = "local"
LOCAL_FILES_PATH = "/local-files"
# Signs links to local files. New on every start, so links don't outlive the server.
_LINK_KEY = secrets.token_bytes(32)


class StorageError(Exception):
    """The file could not be stored, or no link could be made to it."""


def upload(bucket: str, path: str, content: bytes, content_type: str) -> None:
    """Store a file at the path in the bucket."""
    settings = get_settings()
    if settings.storage_backend == "local":
        target = local_file(bucket, path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        return
    url = f"{settings.supabase_url}/storage/v1/object/{bucket}/{path}"
    headers = {**_auth_headers(), "Content-Type": content_type}
    try:
        response = httpx.post(url, content=content, headers=headers, timeout=UPLOAD_TIMEOUT_SECONDS)
        response.raise_for_status()
    except httpx.HTTPError as error:
        raise StorageError(f"Upload failed: {type(error).__name__}") from error


def download(bucket: str, path: str) -> bytes:
    """The file at the path in the bucket, such as a student's uploaded answer for the AI tutor."""
    settings = get_settings()
    if settings.storage_backend == "local":
        target = local_file(bucket, path)
        if not target.is_file():
            raise StorageError("File not found")
        return target.read_bytes()
    url = f"{settings.supabase_url}/storage/v1/object/authenticated/{bucket}/{path}"
    try:
        response = httpx.get(url, headers=_auth_headers(), timeout=UPLOAD_TIMEOUT_SECONDS)
        response.raise_for_status()
    except httpx.HTTPError as error:
        raise StorageError(f"Download failed: {type(error).__name__}") from error
    return response.content


def remove(bucket: str, paths: list[str]) -> None:
    """Delete the files at these paths in the bucket. Paths with no file are skipped."""
    settings = get_settings()
    if settings.storage_backend == "local":
        for path in paths:
            local_file(bucket, path).unlink(missing_ok=True)
        return
    url = f"{settings.supabase_url}/storage/v1/object/{bucket}"
    # Supabase deletes up to 1,000 paths per request.
    for start in range(0, len(paths), REMOVE_BATCH):
        try:
            response = httpx.request(
                "DELETE",
                url,
                json={"prefixes": paths[start : start + REMOVE_BATCH]},
                headers=_auth_headers(),
                timeout=UPLOAD_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise StorageError(f"Delete failed: {type(error).__name__}") from error


def upload_pdf(path: str, content: bytes) -> None:
    """Upload a PDF to the assignment PDF bucket at the given path."""
    upload(get_settings().supabase_pdf_bucket, path, content, "application/pdf")


def signed_url(bucket: str, path: str, expires_in_seconds: int) -> str:
    """A link that opens the private file for a limited time."""
    settings = get_settings()
    if settings.storage_backend == "local":
        local_file(bucket, path)
        expires = int(time.time()) + expires_in_seconds
        query = urlencode({"expires": expires, "signature": _signature(bucket, path, expires)})
        return f"{settings.public_api_url}{LOCAL_FILES_PATH}/{bucket}/{quote(path)}?{query}"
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


def local_file(bucket: str, path: str) -> Path:
    """Where a file lives with STORAGE_BACKEND=local. Only with ENV=local, only for the app's own
    buckets, and never outside the storage folder."""
    settings = get_settings()
    if settings.env != LOCAL_ENV:
        raise StorageError("Local file storage only works with ENV=local")
    if bucket not in (settings.supabase_pdf_bucket, settings.supabase_files_bucket):
        raise StorageError("Unknown bucket")
    root = Path(settings.local_storage_dir).resolve()
    target = (root / bucket / path).resolve()
    if not target.is_relative_to(root / bucket):
        raise StorageError("Path outside the storage folder")
    return target


def open_local_file(bucket: str, path: str, expires: int, signature: str) -> Path:
    """The local file a signed link points at. Raises StorageError for a wrong or expired
    signature, or a file that isn't there."""
    if expires < time.time() or not hmac.compare_digest(
        signature, _signature(bucket, path, expires)
    ):
        raise StorageError("Link is invalid or expired")
    target = local_file(bucket, path)
    if not target.is_file():
        raise StorageError("File not found")
    return target


def _signature(bucket: str, path: str, expires: int) -> str:
    message = f"{bucket}/{path}:{expires}".encode()
    return hmac.new(_LINK_KEY, message, hashlib.sha256).hexdigest()
