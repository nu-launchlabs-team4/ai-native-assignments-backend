
"""Tests for PDF text extraction and AI question parsing."""

from dataclasses import dataclass, field

import pymupdf
import pytest

from app.ai.llm import Turn
from app.assignments import pdf_parser
from app.assignments.pdf_parser import (
    PDFExtractionError,
    PDFParsingError,
    extract_pdf_text,
    parse_assignment_with_llm,
)


def create_test_pdf() -> bytes:
    """Create a two-page PDF containing sample text."""
    document = pymupdf.open()

    first_page = document.new_page()
    first_page.insert_text((72, 72), "Question 1: Write a Python function.")

    second_page = document.new_page()
    second_page.insert_text((72, 72), "Question 2: Explain your approach.")

    content = document.tobytes()
    document.close()

    return content


def test_extract_pdf_text_preserves_page_order() -> None:
    """Text from all pages should be extracted in the correct order."""
    pdf_content = create_test_pdf()

    result = extract_pdf_text(pdf_content)

    assert "Question 1" in result
    assert "Question 2" in result
    assert result.index("Question 1") < result.index("Question 2")


def test_extract_pdf_text_rejects_invalid_pdf() -> None:
    """An invalid PDF should raise PDFExtractionError."""
    with pytest.raises(PDFExtractionError):
        extract_pdf_text(b"This is not a PDF")


def test_extract_pdf_text_rejects_empty_pdf() -> None:
    """A valid PDF without text should raise PDFExtractionError."""
    document = pymupdf.open()
    document.new_page()
    pdf_content = document.tobytes()
    document.close()

    with pytest.raises(PDFExtractionError):
        extract_pdf_text(pdf_content)


@dataclass
class MockLLM:
    """A fake LLM that returns a predefined response."""

    response: str
    calls: list[tuple[str, list[Turn], int]] = field(default_factory=list)

    def reply(self, system: str, turns: list[Turn], max_tokens: int) -> str:
        self.calls.append((system, turns, max_tokens))
        return self.response


def test_parse_assignment_with_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    """The LLM response should become a validated assignment."""
    mock = MockLLM(
        response="""{
            "title": "Python Assignment",
            "instructions": "Answer all questions.",
            "questions": [
                {
                    "prompt": "Write a function to find the largest number.",
                    "answer_type": "code",
                    "language": "python"
                },
                {
                    "prompt": "Explain how a for loop works.",
                    "answer_type": "text",
                    "language": null
                }
            ]
        }"""
    )

    monkeypatch.setattr(pdf_parser, "get_llm", lambda: mock)

    result = parse_assignment_with_llm("Question 1: Write a Python function.")

    assert result.title == "Python Assignment"
    assert len(result.questions) == 2
    assert result.questions[0].answer_type == "code"
    assert result.questions[0].language == "python"
    assert result.questions[1].answer_type == "text"
    assert len(mock.calls) == 1
    assert mock.calls[0][1][0].content == "Question 1: Write a Python function."


def test_parse_assignment_with_llm_rejects_invalid_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Invalid JSON should raise PDFParsingError."""
    mock = MockLLM(response="This is not valid JSON.")

    monkeypatch.setattr(pdf_parser, "get_llm", lambda: mock)

    with pytest.raises(PDFParsingError):
        parse_assignment_with_llm("Some PDF text.")


def test_parse_assignment_with_llm_rejects_invalid_question(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A code question without a language should fail validation."""
    mock = MockLLM(
        response="""{
            "title": "Programming Assignment",
            "instructions": "",
            "questions": [
                {
                    "prompt": "Write a Python function.",
                    "answer_type": "code",
                    "language": null
                }
            ]
        }"""
    )

    monkeypatch.setattr(pdf_parser, "get_llm", lambda: mock)

    with pytest.raises(PDFParsingError):
        parse_assignment_with_llm("Write a Python function.")
