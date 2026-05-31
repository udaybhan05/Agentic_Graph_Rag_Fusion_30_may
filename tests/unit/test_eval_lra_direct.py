"""Unit tests for _eval_lra — direct-path queries skip sources check."""

from __future__ import annotations

import importlib.util
from pathlib import Path


def _load_eval_lra():
    """Import _eval_lra directly from the script."""
    import sys

    mod_name = "golden_query_suite_direct"
    if mod_name in sys.modules:
        return sys.modules[mod_name]._eval_lra

    spec = importlib.util.spec_from_file_location(
        mod_name,
        Path(__file__).parent.parent.parent / "scripts" / "golden_query_suite.py",
    )
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod._eval_lra


_eval_lra = _load_eval_lra()

_BODY_WITH_ANSWER_NO_SOURCES = {"answer": "This is a direct LLM response.", "sources": []}
_BODY_WITH_SOURCES = {"answer": "Answer with sources.", "sources": ["doc1", "doc2"]}


class TestEvalLraDirect:
    """_eval_lra behaviour for direct-path vs domain-path queries."""

    def test_direct_path_passes_with_empty_sources(self) -> None:
        """Direct-response queries must PASS even without sources."""
        passed, note = _eval_lra(200, _BODY_WITH_ANSWER_NO_SOURCES, "", expected_tool_path="direct")
        assert passed is True, f"Expected PASS for direct path, got FAIL: {note}"

    def test_domain_path_fails_with_empty_sources(self) -> None:
        """Domain-search queries must FAIL when sources are empty."""
        passed, note = _eval_lra(200, _BODY_WITH_ANSWER_NO_SOURCES, "", expected_tool_path="domain")
        assert passed is False, "Expected FAIL for domain path with no sources"
        assert "no sources" in note.lower()

    def test_domain_path_default_fails_with_empty_sources(self) -> None:
        """Default tool path is 'domain', so empty sources fail by default."""
        passed, note = _eval_lra(200, _BODY_WITH_ANSWER_NO_SOURCES, "")
        assert passed is False

    def test_direct_path_fails_with_empty_answer(self) -> None:
        """Direct-response still requires a non-empty answer."""
        passed, note = _eval_lra(200, {"answer": "", "sources": []}, "", expected_tool_path="direct")
        assert passed is False
        assert "empty answer" in note

    def test_domain_path_passes_with_sources(self) -> None:
        """Domain path PASS when sources are present."""
        passed, note = _eval_lra(200, _BODY_WITH_SOURCES, "", expected_tool_path="domain")
        assert passed is True

    def test_direct_path_passes_with_sources(self) -> None:
        """Direct path also works fine when sources happen to be present."""
        passed, note = _eval_lra(200, _BODY_WITH_SOURCES, "", expected_tool_path="direct")
        assert passed is True

    def test_http_error_fails_regardless_of_path(self) -> None:
        """HTTP errors always fail, regardless of expected_tool_path."""
        for path in ("domain", "direct"):
            passed, _ = _eval_lra(500, {}, "", expected_tool_path=path)
            assert passed is False, f"Expected FAIL for HTTP 500 with path={path}"
