"""Read the text out of an assignment PDF with PyMuPDF."""

import pymupdf

# Enough for a long handout; more would only slow the model down.
MAX_PAGES = 50
MAX_TEXT_CHARS = 60_000


class UnreadablePdfError(Exception):
    """The PDF can't be opened or read. The message is safe to show to the professor."""


def extract_text(content: bytes) -> str:
    """The PDF's text, page by page. Empty for a scanned PDF with no text in it."""
    try:
        document = pymupdf.open(stream=content, filetype="pdf")
    except (pymupdf.FileDataError, RuntimeError, ValueError) as exc:
        raise UnreadablePdfError("This PDF can't be read. Try saving it again as a PDF") from exc
    with document:
        if document.needs_pass:
            raise UnreadablePdfError("This PDF is password-protected. Remove the password first")
        pages = [document[index].get_text() for index in range(min(document.page_count, MAX_PAGES))]
    return "\n\n".join(page.strip() for page in pages if page.strip())[:MAX_TEXT_CHARS]
