"""What an answer looks like for each answer type, and when it counts as answered.

Every answer is stored as one string per question. Most types are plain text; a link
answer is a JSON object of label to URL: {"Deployed app": "https://…"}.
"""

import json
from urllib.parse import urlsplit

from fastapi import HTTPException

from app.assignments.models import Question
from app.core.constants import MAX_URL_CHARS, AnswerType

# A literal, because Starlette is renaming its 422 constant.
HTTP_UNPROCESSABLE = 422
NOT_LINKS = "A link answer must be an object of link label to URL"
UNKNOWN_LINK = "A link answer has a label that the question doesn't ask for"
BAD_URL = "Each link must be a full https:// address, such as https://my-app.vercel.app"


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


def check_answer(question: Question, content: str) -> None:
    """Refuse a saved answer whose shape is wrong for its question. Drafts may be incomplete."""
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


def is_answered(question: Question, content: str) -> bool:
    """Whether the question counts as answered: text written, or every link given."""
    if question.answer_type == AnswerType.LINK:
        links = parse_links(content)
        return all(links.get(label, "").strip() for label in question.link_labels or [])
    return bool(content.strip())


def describe(question: Question, content: str) -> str:
    """The answer as the AI tutor reads it. Links are text only: nothing ever opens them."""
    if question.answer_type == AnswerType.LINK:
        links = parse_links(content)
        lines = [
            f"{label}: {links.get(label) or '(not given yet)'}"
            for label in question.link_labels or []
        ]
        return "\n".join(lines)
    return content
