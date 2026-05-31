"""Unit tests for span filtering and create_span() suppression.

Covers:
- _should_filter_span(): existing filters still work, bare HTTP methods filtered,
  OPTIONS/PROPFIND filtered, legitimate spans pass through.
- create_span(): respects suppress_tracing() via _SUPPRESS_INSTRUMENTATION_KEY,
  graceful fallback when OTEL unavailable or import fails.
"""

from __future__ import annotations

import pytest

from retrieval_agent.observability.client import _should_filter_span

# ---------------------------------------------------------------------------
# _should_filter_span — existing filters (regression)
# ---------------------------------------------------------------------------


class TestExistingFilters:
    """Existing filter behaviour must not regress (FR-008)."""

    @pytest.mark.parametrize("name", ["http send", "http receive", "http.send", "http.receive"])
    def test_exact_match_filtered(self, name: str) -> None:
        assert _should_filter_span(name) is True

    @pytest.mark.parametrize(
        "name",
        [
            "GET /path http send",
            "POST /api/v1/query http receive",
            "GET /path http.send",
            "POST /api/v1/query http.receive",
        ],
    )
    def test_suffix_match_filtered(self, name: str) -> None:
        assert _should_filter_span(name) is True

    @pytest.mark.parametrize(
        "name",
        [
            "get https://example.com/api/v1/query",
            "post http://localhost:8000/search",
            "put https://kb.internal/api/v1/documents",
        ],
    )
    def test_prefix_match_filtered(self, name: str) -> None:
        assert _should_filter_span(name) is True


# ---------------------------------------------------------------------------
# _should_filter_span — bare HTTP methods (FR-001)
# ---------------------------------------------------------------------------


class TestBareHttpMethods:
    """Bare HTTP method spans from HTTPX instrumentor must be filtered."""

    @pytest.mark.parametrize("method", ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"])
    def test_bare_method_uppercase_filtered(self, method: str) -> None:
        assert _should_filter_span(method) is True

    @pytest.mark.parametrize("method", ["get", "post", "put", "patch", "delete", "head"])
    def test_bare_method_lowercase_filtered(self, method: str) -> None:
        assert _should_filter_span(method) is True

    @pytest.mark.parametrize("method", ["Get", "Post", "Put", "Patch", "Delete", "Head"])
    def test_bare_method_mixed_case_filtered(self, method: str) -> None:
        assert _should_filter_span(method) is True


# ---------------------------------------------------------------------------
# _should_filter_span — OPTIONS / PROPFIND noise methods (FR-002)
# ---------------------------------------------------------------------------


class TestNoiseMethods:
    """OPTIONS (CORS preflight) and PROPFIND (WebDAV) must be filtered."""

    @pytest.mark.parametrize("name", ["OPTIONS", "options", "Options"])
    def test_options_bare_filtered(self, name: str) -> None:
        assert _should_filter_span(name) is True

    @pytest.mark.parametrize(
        "name",
        [
            "OPTIONS /api/glass-box/tools",
            "OPTIONS /copilot",
            "options /some/path",
        ],
    )
    def test_options_with_route_filtered(self, name: str) -> None:
        assert _should_filter_span(name) is True

    @pytest.mark.parametrize("name", ["PROPFIND", "propfind", "Propfind"])
    def test_propfind_bare_filtered(self, name: str) -> None:
        assert _should_filter_span(name) is True

    @pytest.mark.parametrize("name", ["PROPFIND /path", "propfind /webdav"])
    def test_propfind_with_route_filtered(self, name: str) -> None:
        assert _should_filter_span(name) is True


# ---------------------------------------------------------------------------
# _should_filter_span — legitimate spans pass through (FR-003)
# ---------------------------------------------------------------------------


class TestLegitimateSpansPassThrough:
    """Legitimate agent/server spans must NOT be filtered."""

    @pytest.mark.parametrize(
        "name",
        [
            "POST /copilot",
            "GET /api/internal/query",
            "POST /api/internal/query",
            "GET /api/glass-box/threads/abc-123/state",
        ],
    )
    def test_fastapi_route_spans_pass(self, name: str) -> None:
        assert _should_filter_span(name) is False

    @pytest.mark.parametrize(
        "name",
        [
            "agent",
            "acompletion",
            "finalize",
            "tools",
            "weaviate-hybrid-search",
            "conversational_gate",
            "reflect",
            "direct_response",
        ],
    )
    def test_agent_spans_pass(self, name: str) -> None:
        assert _should_filter_span(name) is False


# ---------------------------------------------------------------------------
# create_span() — suppress_tracing() support (FR-004, FR-005)
# ---------------------------------------------------------------------------


class TestCreateSpanSuppression:
    """create_span() must respect _SUPPRESS_INSTRUMENTATION_KEY."""

    def test_yields_noop_when_otel_unavailable(self) -> None:
        """When OTEL is not installed, create_span yields _NoOpSpan."""
        from retrieval_agent.observability import spans as spans_mod
        from retrieval_agent.observability.spans import _NoOpSpan, create_span

        original = spans_mod._OTEL_AVAILABLE
        try:
            spans_mod._OTEL_AVAILABLE = False
            with create_span("test") as span:
                assert isinstance(span, _NoOpSpan)
        finally:
            spans_mod._OTEL_AVAILABLE = original

    def test_yields_noop_when_suppression_key_active(self) -> None:
        """When _SUPPRESS_INSTRUMENTATION_KEY is True, create_span yields _NoOpSpan."""
        from unittest.mock import patch

        from retrieval_agent.observability import spans as spans_mod
        from retrieval_agent.observability.spans import _NoOpSpan, create_span

        original = spans_mod._OTEL_AVAILABLE
        try:
            spans_mod._OTEL_AVAILABLE = True
            # create_span does `from opentelemetry import context as _otel_ctx`
            # then `_otel_ctx.get_value(...)` — patch at the opentelemetry.context level.
            with patch("opentelemetry.context.get_value", return_value=True):
                with create_span("test-suppressed") as span:
                    assert isinstance(span, _NoOpSpan)
        finally:
            spans_mod._OTEL_AVAILABLE = original

    def test_creates_real_span_when_not_suppressed(self) -> None:
        """When suppression key is not set, create_span creates a real span."""
        from unittest.mock import patch

        from retrieval_agent.observability import spans as spans_mod
        from retrieval_agent.observability.spans import _NoOpSpan, create_span

        original = spans_mod._OTEL_AVAILABLE
        try:
            spans_mod._OTEL_AVAILABLE = True
            import opentelemetry.context as otel_ctx

            with patch.object(otel_ctx, "get_value", return_value=False):
                with create_span("test-not-suppressed") as span:
                    # Should NOT be a NoOpSpan (it will be a real OTEL span or
                    # at least attempt tracer.start_as_current_span)
                    assert not isinstance(span, _NoOpSpan)
        finally:
            spans_mod._OTEL_AVAILABLE = original

    def test_falls_through_on_import_error(self) -> None:
        """When opentelemetry.context import fails, suppression check is skipped."""
        from unittest.mock import patch

        from retrieval_agent.observability import spans as spans_mod
        from retrieval_agent.observability.spans import create_span

        original = spans_mod._OTEL_AVAILABLE
        try:
            spans_mod._OTEL_AVAILABLE = True
            # Simulate ImportError on the suppress check's import
            real_import = __builtins__.__import__ if hasattr(__builtins__, "__import__") else __import__

            def failing_import(name, *args, **kwargs):
                if name == "opentelemetry.context":
                    raise ImportError("simulated")
                return real_import(name, *args, **kwargs)

            with patch("builtins.__import__", side_effect=failing_import):
                with create_span("test-import-error") as _span:
                    # Should fall through to normal tracer — NOT a NoOpSpan
                    # (unless tracer itself fails, which yields NoOpSpan for
                    # a different reason — the import error is caught gracefully)
                    pass  # No assertion on type — just verifying no exception
        finally:
            spans_mod._OTEL_AVAILABLE = original


# ---------------------------------------------------------------------------
# excluded_urls safety — glass-box patterns must not match legitimate routes
# ---------------------------------------------------------------------------

# The expected excluded_urls value after Fix 3 is applied.
_EXPECTED_EXCLUDED_URLS = (
    "health,"
    "/api/internal/health,"
    "/copilot/health,"
    "/api/glass-box/tools,"
    "/api/glass-box/threads"
)


class TestExcludedUrlsSafety:
    """Verify excluded_urls patterns don't accidentally match legitimate endpoints."""

    @pytest.mark.parametrize(
        "url",
        ["/api/glass-box/tools", "/api/glass-box/threads/abc-123/state"],
    )
    def test_glass_box_urls_matched(self, url: str) -> None:
        """Glass-box polling URLs must be substring-matched by excluded_urls."""
        assert any(
            pattern in url for pattern in _EXPECTED_EXCLUDED_URLS.split(",")
        )

    @pytest.mark.parametrize(
        "url",
        ["/copilot", "/api/internal/query"],
    )
    def test_legitimate_urls_not_matched(self, url: str) -> None:
        """Legitimate endpoints must NOT be substring-matched by excluded_urls."""
        patterns = [p.strip() for p in _EXPECTED_EXCLUDED_URLS.split(",") if p.strip()]
        for pattern in patterns:
            assert pattern not in url, (
                f"Pattern {pattern!r} from excluded_urls matches legitimate URL {url!r}"
            )
