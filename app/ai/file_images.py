"""A student's uploaded files (file answers) as pictures the AI tutor can read.

The tutor used to see only each file's name and caption. Now it gets the pages too, so it can
give feedback on a handwritten derivation or a drawn diagram. Every file is drawn again at a
bounded size, a PDF page by page, which keeps the pictures within the model's limits and drops
anything else the file carried, such as a photo's location.
"""

import logging
from dataclasses import dataclass

import pymupdf

from app.ai.llm import Image
from app.assignments import storage
from app.assignments.models import Question
from app.core.config import get_settings
from app.core.constants import AnswerType, Step
from app.submissions.answers import parse_files
from app.submissions.models import Submission

logger = logging.getLogger(__name__)

# Enough for a page or two of working per question, without one long scan using up the reply.
MAX_PAGES_PER_FILE = 4
MAX_IMAGES = 8
# The longest side, in pixels: sharp enough for handwriting, small enough for the model.
MAX_SIDE_PX = 1568

# What a file is, from its first bytes, never its name.
SIGNATURES = {b"%PDF-": "pdf", b"\x89PNG\r\n\x1a\n": "png", b"\xff\xd8\xff": "jpeg"}


@dataclass(frozen=True)
class FilePage:
    """One picture for the tutor, and what it is, such as "Question 3, notes.pdf, page 1 of 2"."""

    label: str
    image: Image


def answer_images(submission: Submission) -> list[FilePage]:
    """The pages of this student's uploaded files, question by question, from their latest
    answers (the revision if there is one, else the attempt). Files that can't be read are
    skipped: the tutor still has their names and captions."""
    revision = submission.answers_for(Step.REVISE)
    answers = revision or submission.answers_for(Step.ATTEMPT)
    bucket = get_settings().supabase_files_bucket
    pages: list[FilePage] = []
    for question in sorted(submission.assignment.questions, key=lambda item: item.position):
        if question.answer_type != AnswerType.FILE or question.id not in answers:
            continue
        for item in parse_files(answers[question.id]):
            room = MAX_IMAGES - len(pages)
            if room <= 0:
                return pages
            pages += _file_pages(question, bucket, item, room)
    return pages


def _file_pages(question: Question, bucket: str, item: dict[str, str], room: int) -> list[FilePage]:
    try:
        content = storage.download(bucket, item["path"])
    except storage.StorageError as error:
        logger.warning("Couldn't read a file for the tutor: %s", error)
        return []
    images = render(content, min(room, MAX_PAGES_PER_FILE))
    return [
        FilePage(
            label=f"Question {question.position}, {item['name']}"
            + (f", page {number} of {len(images)}" if len(images) > 1 else ""),
            image=image,
        )
        for number, image in enumerate(images, start=1)
    ]


def render(content: bytes, max_pages: int) -> list[Image]:
    """The file's pages as PNG pictures no bigger than MAX_SIDE_PX. Empty if it isn't a PDF,
    PNG or JPEG, or can't be opened."""
    kind = next(
        (name for signature, name in SIGNATURES.items() if content.startswith(signature)), None
    )
    if kind is None:
        return []
    try:
        document = pymupdf.open(stream=content, filetype=kind)
    except (pymupdf.FileDataError, RuntimeError, ValueError):
        logger.warning("Couldn't open a %s for the tutor", kind)
        return []
    with document:
        if document.needs_pass:
            return []
        images = []
        for page in list(document)[:max_pages]:
            scale = min(1.0 * MAX_SIDE_PX / max(page.rect.width, page.rect.height), 3.0)
            pixmap = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
            images.append(Image(media_type="image/png", data=pixmap.tobytes("png")))
        return images
