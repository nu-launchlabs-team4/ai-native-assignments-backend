import pymupdf

from app.assignments.pdf_text import clean_text, extract_text


def test_clean_text_drops_control_characters_but_keeps_tabs_and_line_breaks() -> None:
    assert (
        clean_text("Mean\x00 vs\x07 median\tpart a\nPart b\r\n\x7f")
        == "Mean vs median\tpart a\nPart b\r\n"
    )


def test_extract_text_reads_each_page() -> None:
    document = pymupdf.open()
    for text in ("Question 1: find the mean.", "Question 2: explain why."):
        document.new_page().insert_text((72, 72), text)

    text = extract_text(document.tobytes())

    assert text == "Question 1: find the mean.\n\nQuestion 2: explain why."
