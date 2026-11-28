"""What an answer looks like for each answer type, and when it counts as answered.

Every answer is stored as one string per question. Most types are plain text. A link
answer is a JSON object of label to URL: {"Deployed app": "https://…"}. A file answer is a
JSON list of the files the student uploaded: [{"path": …, "name": …, "caption": …}].
"""

import json
import uuid
from urllib.parse import urlsplit

from fastapi import HTTPException

from app.assignments.models import Question
from app.core.constants import (
    MAX_FILE_CAPTION_CHARS,
    MAX_FILE_NAME_CHARS,
    MAX_FILES_PER_ANSWER,
    MAX_URL_CHARS,
    AnswerType,
)

# A literal, because Starlette is renaming its 422 constant.
HTTP_UNPROCESSABLE = 422
NOT_LINKS = "A link answer must be an object of link label to URL"
UNKNOWN_LINK = "A link answer has a label that the question doesn't ask for"
BAD_URL = "Each link must be a full https:// address, such as https://my-app.vercel.app"
NOT_FILES = "A file answer must be a list of uploaded files, each with a path, name and caption"
TOO_MANY_FILES = f"Attach at most {MAX_FILES_PER_ANSWER} files to one question"
NOT_YOUR_FILE = "A file answer lists a file that wasn't uploaded to this question"


def parse_links(content: str) -> dict[str, str]:
    """The links in a link answer, by label. An empty or unreadable answer has none."""
    try:
        data = json.loads(content) if content.strip() else {}
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(label): str(url) for label, url in data.items() if isinstance(url, str)}


def is_valid_url(url: str) -> bool:
    """An https address with a host, no spaces, and not too long."""
    if len(url) > MAX_URL_CHARS or any(character.isspace() for character in url):
        return False
    parts = urlsplit(url)
    return parts.scheme == "https" and bool(parts.hostname) and "." in parts.hostname


def files_folder(submission_id: uuid.UUID, question_id: uuid.UUID) -> str:
    """Where a question's uploaded files live in the files bucket."""
    return f"{submission_id}/{question_id}/"


def parse_files(content: str) -> list[dict[str, str]]:
    """The files in a file answer. An empty or unreadable answer has none."""
    try:
        data = json.loads(content) if content.strip() else []
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    return [
        {key: str(item.get(key, "")) for key in ("path", "name", "caption")}
        for item in data
        if isinstance(item, dict)
    ]


def check_answer(question: Question, content: str, submission_id: uuid.UUID) -> None:
    """Refuse a saved answer whose shape is wrong for its question. Drafts may be incomplete."""
    if question.answer_type == AnswerType.FILE:
        _check_files(question, content, submission_id)
        return
    if question.answer_type != AnswerType.LINK:
        return
    if content.strip():
        try:
            data = json.loads(content)
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=NOT_LINKS) from exc
        if not isinstance(data, dict) or not all(isinstance(url, str) for url in data.values()):
            raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=NOT_LINKS)
    links = parse_links(content)
    if not set(links) <= set(question.link_labels or []):
        raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=UNKNOWN_LINK)
    # An empty link is a draft still being filled in; a filled one must be a real address.
    if any(url.strip() and not is_valid_url(url.strip()) for url in links.values()):
        raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=BAD_URL)


def _check_files(question: Question, content: str, submission_id: uuid.UUID) -> None:
    if not content.strip():
        return
    try:
        data = json.loads(content)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=NOT_FILES) from exc
    keys = {"path", "name", "caption"}
    if not isinstance(data, list) or not all(
        isinstance(item, dict)
        and set(item) == keys
        and all(isinstance(v, str) for v in item.values())
        for item in data
    ):
        raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=NOT_FILES)
    if len(data) > MAX_FILES_PER_ANSWER:
        raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=TOO_MANY_FILES)
    folder = files_folder(submission_id, question.id)
    for item in data:
        # Only files uploaded to this student's own question folder, so an answer can't
        # point at someone else's file. No "..", so the path can't climb out of it.
        if not item["path"].startswith(folder) or ".." in item["path"]:
            raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=NOT_YOUR_FILE)
        if len(item["name"]) > MAX_FILE_NAME_CHARS or len(item["caption"]) > MAX_FILE_CAPTION_CHARS:
            raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=NOT_FILES)


def is_answered(question: Question, content: str) -> bool:
    """Whether the question counts as answered: text written, every link given, or a file."""
    if question.answer_type == AnswerType.FILE:
        return len(parse_files(content)) > 0
    if question.answer_type == AnswerType.LINK:
        links = parse_links(content)
        return all(links.get(label, "").strip() for label in question.link_labels or [])
    return bool(content.strip())


def describe(question: Question, content: str) -> str:
    """The answer as the AI tutor reads it. Links are text only: nothing ever opens them.
    Files are their names and the student's captions."""
    if question.answer_type == AnswerType.FILE:
        files = parse_files(content)
        if not files:
            return "(no files attached yet)"
        return "\n".join(
            f"File: {item['name']}"
            + (f". Student's caption: {item['caption']}" if item["caption"] else "")
            for item in files
        )
    if question.answer_type == AnswerType.LINK:
        links = parse_links(content)
        lines = [
            f"{label}: {links.get(label) or '(not given yet)'}"
            for label in question.link_labels or []
        ]
        return "\n".join(lines)
    return content
