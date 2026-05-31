"""Unit tests for shared metadata extraction helpers."""

import pytest

from retrieval_agent.tools.definitions._metadata import (
    _MAX_TITLE_RECURSION_DEPTH,
    extract_document_id,
    extract_document_title,
    validate_document_id,
)


class TestExtractDocumentTitle:

    def test_flat_title_key(self) -> None:
        assert extract_document_title({"title": "Annual Report"}) == "Annual Report"

    def test_filename_strips_extension(self) -> None:
        assert extract_document_title({"filename": "report.pdf"}) == "report"

    def test_nested_one_level(self) -> None:
        meta = {"document_metadata": {"title": "From Nested"}}
        assert extract_document_title(meta) == "From Nested"

    def test_stops_at_max_depth(self) -> None:
        meta: dict = {}
        current = meta
        for _ in range(_MAX_TITLE_RECURSION_DEPTH + 1):
            nested: dict = {}
            current["document"] = nested
            current = nested
        current["title"] = "Too Deep"

        assert extract_document_title(meta) is None

    def test_returns_title_at_exact_max_depth(self) -> None:
        meta: dict = {}
        current = meta
        for _ in range(_MAX_TITLE_RECURSION_DEPTH):
            nested: dict = {}
            current["document"] = nested
            current = nested
        current["title"] = "Just Right"

        assert extract_document_title(meta) == "Just Right"


class TestValidateDocumentId:

    @pytest.mark.parametrize(
        "doc_id",
        ["abc123", "doc-1", "DOC_42", "a", "abc-def_ghi-123"],
    )
    def test_valid_ids(self, doc_id: str) -> None:
        assert validate_document_id(doc_id) is True

    @pytest.mark.parametrize(
        "doc_id",
        [
            "../../admin/secrets",
            "../etc/passwd",
            "doc/sub",
            "doc\\sub",
            "doc id",
            "",
            "doc?q=1",
            "doc#frag",
        ],
    )
    def test_invalid_ids(self, doc_id: str) -> None:
        assert validate_document_id(doc_id) is False


class TestExtractDocumentId:

    def test_simple(self) -> None:
        assert extract_document_id({"document_id": "abc-123"}) == "abc-123"

    def test_camel_case_key(self) -> None:
        assert extract_document_id({"documentId": "xyz"}) == "xyz"

    def test_strips_whitespace(self) -> None:
        assert extract_document_id({"document_id": "  abc  "}) == "abc"

    def test_none_when_missing(self) -> None:
        assert extract_document_id({"other_key": "val"}) is None
