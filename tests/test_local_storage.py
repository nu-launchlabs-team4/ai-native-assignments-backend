"""Tests for keeping uploaded files on this machine (STORAGE_BACKEND=local, #77)."""

from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from app.assignments import storage
from app.core.config import get_settings

PDF = b"%PDF-1.7\nlocal\n%%EOF"


@pytest.fixture
def local(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(tmp_path))
    monkeypatch.setenv("ENV", "local")
    get_settings.cache_clear()
    yield tmp_path
    monkeypatch.undo()
    get_settings.cache_clear()


def relative(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.path}?{parts.query}"


def test_an_upload_is_kept_in_the_local_folder(local: Path) -> None:
    storage.upload_pdf("assignments/a1/x.pdf", PDF)

    assert (local / "assignment-pdfs" / "assignments/a1/x.pdf").read_bytes() == PDF


def test_a_signed_link_opens_the_file(local: Path, client: TestClient) -> None:
    storage.upload("submission-files", "s1/q1/a.png", b"\x89PNG\r\n\x1a\nx", "image/png")

    url = storage.signed_url("submission-files", "s1/q1/a.png", 600)
    response = client.get(relative(url))

    assert url.startswith("http://localhost:8010/local-files/submission-files/s1/q1/a.png?")
    assert response.status_code == 200
    assert response.content == b"\x89PNG\r\n\x1a\nx"
    assert response.headers["content-type"] == "image/png"
    assert response.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize("change", ["signature", "path", "expired"])
def test_a_changed_or_expired_link_is_not_found(
    local: Path, client: TestClient, change: str
) -> None:
    storage.upload_pdf("assignments/a1/x.pdf", PDF)
    storage.upload_pdf("assignments/a2/y.pdf", PDF)
    url = relative(
        storage.signed_url(
            "assignment-pdfs", "assignments/a1/x.pdf", -1 if change == "expired" else 600
        )
    )
    if change == "signature":
        url = url[:-4] + "0000"
    if change == "path":
        url = url.replace("a1/x.pdf", "a2/y.pdf")

    response = client.get(url)

    assert response.status_code == 404
    assert response.json()["error"]["message"] == "File not found"


def test_paths_outside_the_folder_and_other_buckets_are_refused(local: Path) -> None:
    with pytest.raises(storage.StorageError):
        storage.local_file("assignment-pdfs", "../../etc/passwd")
    with pytest.raises(storage.StorageError):
        storage.local_file("someone-elses-bucket", "x.pdf")


def test_local_storage_is_refused_outside_local(
    local: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ENV", "staging")
    get_settings.cache_clear()

    with pytest.raises(storage.StorageError, match="only works with ENV=local"):
        storage.upload_pdf("assignments/a1/x.pdf", PDF)


def test_links_are_refused_while_files_go_to_supabase(client: TestClient) -> None:
    response = client.get("/local-files/assignment-pdfs/x.pdf?expires=9999999999&signature=abc")

    assert response.status_code == 404
