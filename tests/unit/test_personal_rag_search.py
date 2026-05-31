"""Unit tests for personal RAG source formatting."""

from retrieval_agent.tools.definitions._metadata import extract_document_title
from retrieval_agent.tools.definitions.personal.personal_rag_search import (
    _format_results_as_numbered_text,
)


def test_personal_results_include_document_title_when_present() -> None:
    rendered = _format_results_as_numbered_text(
        [
            {
                "content": "Personal note excerpt",
                "score": 0.82,
                "metadata": {
                    "document_id": "doc-123",
                    "chunk_index": 4,
                    "filename": "Quarterly_Update_Q1_2026.pdf",
                },
            }
        ]
    )

    assert "DocumentTitle: Quarterly_Update_Q1_2026" in rendered


def test_personal_extract_document_title_from_nested_metadata() -> None:
    title = extract_document_title(
        {
            "document_metadata": {
                "source_path": "/tmp/uploads/meeting_notes_jan.docx",
            }
        }
    )

    assert title == "meeting_notes_jan"
