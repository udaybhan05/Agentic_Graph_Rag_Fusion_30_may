"""AI-569 — pin the silent-filter-drop loud warning behaviour.

AKB's ``SearchFilters`` Pydantic model only declares ``document_id``,
``chunk_index``, ``confidence_score``, ``tags`` and silently drops
anything else (Pydantic v2 default ``extra="ignore"``). LRA's domain
search forwards ``filters={"document_category": ...}`` whenever the
LLM passes a category arg — pre-fix, this filter was a NO-OP end-to-
end. The wrapper now intercepts the drop, logs a structured warning,
and forwards only the AKB-honored keys.

These tests pin:
  1. Unknown filter keys are stripped before AKB sees them.
  2. A ``weaviate_search_dropped_filter_keys`` warning is emitted with
     enough breadcrumb info (the dropped key list + the allowlist).
  3. Allowed filters pass through untouched (the wrapper does NOT
     change behaviour for the existing ``document_id`` plumbing).
  4. ``filters=None`` and ``filters={}`` are no-op safe — no log spam
     on the common no-filter path.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest

from retrieval_agent.core.types import Success
from retrieval_agent.tools.weaviate_search import (
    _AKB_VECTOR_SEARCH_FILTER_ALLOWLIST,
    _filter_known_keys,
    weaviate_hybrid_search,
)

# ---------------------------------------------------------------------------
# Pure helper — no I/O, no logging
# ---------------------------------------------------------------------------


class TestFilterKnownKeys:
    def test_strips_unknown_keys_returns_them_separately(self) -> None:
        kept, dropped = _filter_known_keys(
            {
                "document_id": "abc-123",
                "document_category": "annual_reports",
                "valid_from": "2024-01-01",
            }
        )
        assert kept == {"document_id": "abc-123"}
        assert sorted(dropped) == ["document_category", "valid_from"]

    def test_passes_allowed_keys_unchanged(self) -> None:
        original = {
            "document_id": "doc-1",
            "chunk_index": 5,
            "confidence_score": 0.7,
            "tags": ["t1", "t2"],
        }
        kept, dropped = _filter_known_keys(original)
        assert kept == original
        assert dropped == []
        # The exact set is the AKB Pydantic schema — pin it so a drift
        # in the AKB schemas.py file is caught at unit-test time.
        assert set(_AKB_VECTOR_SEARCH_FILTER_ALLOWLIST) == set(original)

    def test_none_filters_returns_none(self) -> None:
        kept, dropped = _filter_known_keys(None)
        assert kept is None
        assert dropped == []

    def test_empty_filters_returns_none(self) -> None:
        kept, dropped = _filter_known_keys({})
        assert kept is None
        assert dropped == []

    def test_all_unknown_keys_returns_none(self) -> None:
        """If EVERY filter key is unknown, kept must be None (not an
        empty dict). Returning ``{}`` would cause the request body to
        carry an explicit ``"filters": {}`` field, which AKB would
        accept as a no-op but is semantic noise on the wire."""
        kept, dropped = _filter_known_keys({"foo": "bar", "baz": 1})
        assert kept is None
        assert sorted(dropped) == ["baz", "foo"]


# ---------------------------------------------------------------------------
# Integration with weaviate_hybrid_search
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestWeaviateHybridSearchFilterDrop:
    async def _make_client(self) -> Any:
        client = AsyncMock()
        client.search_weaviate = AsyncMock(
            return_value=Success({"results": [], "metadata": {}})
        )
        return client

    async def test_dropped_keys_emit_warning(
        self,
        caplog: pytest.LogCaptureFixture,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """The whole point of this fix is to make the silent drop
        loud. The structlog renderer chain in this project routes to
        stdlib ``logging`` when the test session has configured it
        (most of CI), and direct-to-stdout otherwise. We accept either
        path: scan ``caplog.records`` first, and fall back to
        ``capsys`` for the standalone case. The assertion checks both
        the structlog event name AND the structured
        ``dropped_filter_keys`` payload so SRE dashboards (which key
        off either) can alert reliably, and so a future AKB schema
        upgrade is easy to reconcile against logs.
        """
        import logging

        client = await self._make_client()
        with caplog.at_level(logging.WARNING):
            await weaviate_hybrid_search(
                "annual report",
                client=client,
                filters={"document_category": "annual_reports", "document_id": "doc-1"},
            )

        # ``caplog`` path — structlog's stdlib bridge stores the
        # full event dict on ``record.__dict__`` (key 'message' is
        # the structlog event name; 'dropped_filter_keys' is the
        # structured payload).
        caplog_text = "\n".join(repr(r.__dict__) for r in caplog.records)

        # ``capsys`` path — structlog rendering directly to stdout.
        captured = capsys.readouterr()
        capsys_text = captured.out + captured.err

        haystack = caplog_text + "\n" + capsys_text
        assert "weaviate_search_dropped_filter_keys" in haystack, (
            f"Expected dropped-filter warning event, got: {haystack!r}"
        )
        assert "document_category" in haystack, (
            f"Expected dropped key 'document_category' in warning, got: {haystack!r}"
        )

    async def test_dropped_key_not_forwarded_to_akb(self) -> None:
        """The warning is half the fix; the other half is that AKB
        receives ONLY honored keys. Without this, a future AKB schema
        change that flips ``extra`` from ``ignore`` to ``forbid``
        would 400 every category-filtered search."""
        client = await self._make_client()
        await weaviate_hybrid_search(
            "annual report",
            client=client,
            filters={"document_category": "annual_reports", "document_id": "doc-1"},
        )

        client.search_weaviate.assert_awaited_once()
        call_kwargs = client.search_weaviate.call_args.kwargs
        forwarded_filters = call_kwargs["filters"]
        assert forwarded_filters == {"document_id": "doc-1"}
        assert "document_category" not in (forwarded_filters or {})

    async def test_no_filters_path_does_not_warn(
        self,
        caplog: pytest.LogCaptureFixture,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """The most common call path (no filter at all) must not log
        a per-call warning — that would be log spam at the volume the
        agent searches at."""
        import logging

        client = await self._make_client()
        with caplog.at_level(logging.WARNING):
            await weaviate_hybrid_search("anything", client=client, filters=None)

        caplog_text = "\n".join(repr(r.__dict__) for r in caplog.records)
        stream = capsys.readouterr()
        haystack = caplog_text + "\n" + stream.out + stream.err
        assert "dropped_filter_keys" not in haystack

    async def test_only_allowed_filters_pass_through_unchanged(self) -> None:
        """Pin that the wrapper doesn't accidentally regress the
        existing ``document_id`` filter behaviour while we add the
        unknown-key guard."""
        client = await self._make_client()
        await weaviate_hybrid_search(
            "x", client=client, filters={"document_id": "doc-99"}
        )
        client.search_weaviate.assert_awaited_once()
        forwarded_filters = client.search_weaviate.call_args.kwargs["filters"]
        assert forwarded_filters == {"document_id": "doc-99"}
