"""AI-569 — unit tests for the document-inventory tool.

The inventory tool is the deterministic primitive the agent uses to
answer "latest / most recent / newest X" questions about a document
category. These tests pin the formatter shape (so prompt-cache hashes
stay stable across innocent refactors), the AKB plumbing (sort args
forwarded correctly, unknown categories rejected client-side), and
the corpus-wide degradation guard (no category → no AKB call).
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from retrieval_agent.core.types import Failure, Success
from retrieval_agent.tools.definitions.retrieval.document_inventory import (
    _format_inventory_as_numbered_text,
    create_document_inventory_tool,
)

# ---------------------------------------------------------------------------
# Formatter
# ---------------------------------------------------------------------------


class TestFormatInventoryAsNumberedText:
    def test_orders_by_input_sequence_and_numbers_from_one(self) -> None:
        """The formatter is a pure shape function — it does NOT re-sort.
        Sorting is the AKB endpoint's responsibility (``sort_by`` /
        ``sort_order`` query params). The formatter must preserve the
        order it receives so a `desc` server-side sort keeps newest at
        ``[1]``.
        """
        items = [
            {
                "filename": "Annual_Report_2024.pdf",
                "document_id": "doc-2024",
                "processed_timestamp": "2024-12-15T10:00:00Z",
                "processing_status": "Completed",
            },
            {
                "filename": "Annual_Report_2023.pdf",
                "document_id": "doc-2023",
                "processed_timestamp": "2023-12-12T09:00:00Z",
                "processing_status": "Completed",
            },
        ]

        rendered = _format_inventory_as_numbered_text(
            items,
            category="annual_reports",
            domain_id="emagine",
            total_count=2,
        )

        # Header summarises scope + sort.
        assert "category 'annual_reports'" in rendered
        assert "newest-first" in rendered
        assert "domain: emagine" in rendered

        # Numbering preserves input order.
        first_index = rendered.index("[1]")
        second_index = rendered.index("[2]")
        assert first_index < second_index
        assert rendered.index("2024.pdf") < rendered.index("2023.pdf")

        # Each line surfaces the key fields the agent reasons over.
        for filename, doc_id, ts in (
            ("Annual_Report_2024.pdf", "doc-2024", "2024-12-15T10:00:00Z"),
            ("Annual_Report_2023.pdf", "doc-2023", "2023-12-12T09:00:00Z"),
        ):
            assert filename in rendered
            assert doc_id in rendered
            assert ts in rendered

    def test_total_count_only_shown_when_truncated(self) -> None:
        """When the page covers the full set, the header should NOT
        repeat ``"of N total"`` — that wording wastes tokens for the
        common case (every doc is shown). When the set IS truncated
        (page_size < total_count), the disclosure must surface so the
        agent doesn't claim "the latest is X" without knowing whether
        a more recent doc exists outside the page."""
        items = [
            {
                "filename": "Doc.pdf",
                "document_id": "d1",
                "processed_timestamp": "2024-01-01",
                "processing_status": "Completed",
            }
        ]
        full_page = _format_inventory_as_numbered_text(
            items,
            category="annual_reports",
            domain_id="emagine",
            total_count=1,
        )
        assert "of 1 total" not in full_page

        truncated = _format_inventory_as_numbered_text(
            items,
            category="annual_reports",
            domain_id="emagine",
            total_count=87,
        )
        assert "of 87 total" in truncated

    def test_empty_inventory_returns_explicit_message(self) -> None:
        """An empty list is the most likely cause of a wrong answer — the
        formatter must say so explicitly so the LLM cannot confuse
        ``"no documents"`` with ``"tool errored"``."""
        rendered = _format_inventory_as_numbered_text(
            [], category="annual_reports", domain_id="emagine", total_count=0
        )
        assert "No documents found" in rendered
        assert "annual_reports" in rendered
        assert "emagine" in rendered

    def test_handles_missing_optional_fields(self) -> None:
        """If AKB drops ``processing_status`` or ``processed_timestamp``
        the formatter must still produce a parseable line (the
        ``ProcessedAt: —`` placeholder rather than a crash)."""
        items: list[dict[str, Any]] = [
            {
                "filename": "Partial.pdf",
                "document_id": "d-partial",
                # processed_timestamp + processing_status missing
            }
        ]
        rendered = _format_inventory_as_numbered_text(
            items,
            category="annual_reports",
            domain_id="emagine",
            total_count=1,
        )
        assert "Partial.pdf" in rendered
        assert "ProcessedAt: —" in rendered
        # Missing status must not produce a stray ``Status:`` tail.
        assert "Status:" not in rendered


# ---------------------------------------------------------------------------
# Tool plumbing — guards against silent corpus-wide drift
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestCreateDocumentInventoryTool:
    async def test_rejects_unknown_category_without_calling_akb(self) -> None:
        """If the metadata store knows the category list, an unknown
        category must short-circuit BEFORE we issue an HTTP call.
        Otherwise a typo in the agent's args silently degrades to a
        corpus-wide listing under whatever default AKB returns — the
        exact failure mode this tool exists to prevent."""
        called = {"http": False}

        class _BoomClient:
            def __init__(self, *_args: Any, **_kwargs: Any) -> None:
                pass

            async def list_documents(self, **_kwargs: Any) -> Any:
                called["http"] = True
                raise AssertionError("Should not call AKB for unknown category")

            async def close(self) -> None:
                pass

        with (
            patch(
                "retrieval_agent.tools.definitions.retrieval.document_inventory.KnowledgeBaseClient",
                new=_BoomClient,
            ),
            patch(
                "retrieval_agent.tools.definitions.retrieval.document_inventory.get_metadata_store"
            ) as get_store,
        ):
            store = get_store.return_value
            store.is_initialized = True
            store.get_categories.return_value = ["annual_reports", "policies"]

            tool = create_document_inventory_tool(
                domain_id="emagine",
                description="emagine inventory",
                base_url="http://akb:8000",
            )
            out = await tool.ainvoke({"category": "annual_repots"})  # typo

        assert called["http"] is False
        assert "Unknown category 'annual_repots'" in out
        assert "annual_reports" in out
        assert "policies" in out

    async def test_forwards_sort_and_limit_to_client(self) -> None:
        """The tool's whole value proposition is "sort by date, take
        top N". Pin the wiring so an innocent refactor that flips the
        default ``sort_order`` from ``desc`` to ``asc`` (or drops
        ``page_size`` plumbing) is caught at unit-test time. Without
        this, the agent would silently start reading "the OLDEST
        annual report" as "the latest" — which is exactly the AI-569
        failure mode."""
        captured: dict[str, Any] = {}

        class _RecordingClient:
            def __init__(self, *_args: Any, **_kwargs: Any) -> None:
                pass

            async def list_documents(self, **kwargs: Any) -> Success[dict[str, Any]]:
                captured.update(kwargs)
                return Success(
                    {
                        "items": [
                            {
                                "filename": "A.pdf",
                                "document_id": "a",
                                "processed_timestamp": "2024-01-01",
                                "processing_status": "Completed",
                            }
                        ],
                        "total_count": 1,
                    }
                )

            async def close(self) -> None:
                pass

        with (
            patch(
                "retrieval_agent.tools.definitions.retrieval.document_inventory.KnowledgeBaseClient",
                new=_RecordingClient,
            ),
            patch(
                "retrieval_agent.tools.definitions.retrieval.document_inventory.get_metadata_store"
            ) as get_store,
        ):
            store = get_store.return_value
            store.is_initialized = True
            store.get_categories.return_value = ["annual_reports"]

            tool = create_document_inventory_tool(
                domain_id="emagine",
                description="emagine inventory",
                base_url="http://akb:8000",
            )
            out = await tool.ainvoke({"category": "annual_reports", "limit": 7})

        assert captured == {
            "category": "annual_reports",
            "sort_by": "processed_timestamp",
            "sort_order": "desc",
            "page_size": 7,
        }
        assert "[1] Filename: A.pdf" in out

    async def test_failure_from_akb_surfaces_as_clean_message(self) -> None:
        """A 500 / connect error must bubble up as a clean string the
        agent's reflection step can read — never raise. The agent's
        recovery path treats the string as a regular tool result."""

        class _FailingClient:
            def __init__(self, *_args: Any, **_kwargs: Any) -> None:
                pass

            async def list_documents(self, **_kwargs: Any) -> Failure[Any, str]:
                return Failure("HTTP 503: upstream busy")

            async def close(self) -> None:
                pass

        with (
            patch(
                "retrieval_agent.tools.definitions.retrieval.document_inventory.KnowledgeBaseClient",
                new=_FailingClient,
            ),
            patch(
                "retrieval_agent.tools.definitions.retrieval.document_inventory.get_metadata_store"
            ) as get_store,
        ):
            store = get_store.return_value
            store.is_initialized = True
            store.get_categories.return_value = ["annual_reports"]

            tool = create_document_inventory_tool(
                domain_id="emagine",
                description="emagine inventory",
                base_url="http://akb:8000",
            )
            out = await tool.ainvoke({"category": "annual_reports"})

        assert "Failed to list documents" in out
        assert "HTTP 503" in out

    async def test_invalid_sort_args_rejected_by_args_schema(self) -> None:
        """Sort args are typed as ``SortBy`` / ``SortOrder`` enums on
        the Pydantic ``args_schema``. Pydantic rejects any other value
        with a ``ValidationError`` BEFORE we ever issue an HTTP call —
        even cheaper than the runtime guard. The error message names
        the allowed values so the agent's reflect loop can recover."""
        from pydantic import ValidationError

        class _BoomClient:
            def __init__(self, *_args: Any, **_kwargs: Any) -> None:
                pass

            async def list_documents(self, **_kwargs: Any) -> Any:
                raise AssertionError("Must not call AKB on invalid args")

            async def close(self) -> None:
                pass

        with (
            patch(
                "retrieval_agent.tools.definitions.retrieval.document_inventory.KnowledgeBaseClient",
                new=_BoomClient,
            ),
            patch(
                "retrieval_agent.tools.definitions.retrieval.document_inventory.get_metadata_store"
            ) as get_store,
        ):
            store = get_store.return_value
            store.is_initialized = True
            store.get_categories.return_value = ["annual_reports"]

            tool = create_document_inventory_tool(
                domain_id="emagine",
                description="emagine inventory",
                base_url="http://akb:8000",
            )
            with pytest.raises(ValidationError) as exc_info:
                await tool.ainvoke({"category": "annual_reports", "sort_by": "score"})
            assert "processed_timestamp" in str(exc_info.value)
            assert "filename" in str(exc_info.value)

            with pytest.raises(ValidationError) as exc_info:
                await tool.ainvoke({"category": "annual_reports", "sort_order": "random"})
            assert "desc" in str(exc_info.value)
            assert "asc" in str(exc_info.value)

    async def test_runtime_sort_guard_for_direct_callers(self) -> None:
        """Defense-in-depth: when ``_list`` is invoked directly (not
        through ``args_schema``), the function still emits a friendly
        error string instead of raising. Pydantic enums cover the
        production path; this guard covers ad-hoc scripts and unit
        tests that bypass the tool wrapper.
        """
        from retrieval_agent.tools.definitions.retrieval import document_inventory as mod

        # Patch the module's KnowledgeBaseClient so accidental fall-through
        # would explode loudly, then call the wrapped coroutine directly via
        # the StructuredTool's ``coroutine`` attribute (skips args_schema).
        class _BoomClient:
            def __init__(self, *_args: Any, **_kwargs: Any) -> None:
                pass

            async def list_documents(self, **_kwargs: Any) -> Any:
                raise AssertionError("Must not call AKB on invalid sort args")

            async def close(self) -> None:
                pass

        with (
            patch.object(mod, "KnowledgeBaseClient", new=_BoomClient),
            patch.object(mod, "get_metadata_store") as get_store,
        ):
            store = get_store.return_value
            store.is_initialized = True
            store.get_categories.return_value = ["annual_reports"]

            tool = mod.create_document_inventory_tool(
                domain_id="emagine",
                description="emagine inventory",
                base_url="http://akb:8000",
            )
            # ``coroutine`` bypasses ``args_schema``.
            assert tool.coroutine is not None
            sort_by_out = await tool.coroutine(  # type: ignore[misc]
                category="annual_reports", sort_by="score"
            )
            sort_order_out = await tool.coroutine(  # type: ignore[misc]
                category="annual_reports", sort_order="random"
            )

        assert "Invalid sort_by 'score'" in sort_by_out
        assert "Invalid sort_order 'random'" in sort_order_out

    async def test_uses_canonical_category_spelling_from_store(self) -> None:
        """Categories in AKB are case-sensitive at the row level. The
        tool's input schema lets the agent type any casing — the wrapper
        looks up the canonical spelling from the metadata store and
        forwards that to AKB. Without this, "ANNUAL_REPORTS" would pass
        the validation gate but hit zero rows on the AKB side."""
        captured: dict[str, Any] = {}

        class _RecordingClient:
            def __init__(self, *_args: Any, **_kwargs: Any) -> None:
                pass

            async def list_documents(self, **kwargs: Any) -> Success[dict[str, Any]]:
                captured.update(kwargs)
                return Success({"items": [], "total_count": 0})

            async def close(self) -> None:
                pass

        with (
            patch(
                "retrieval_agent.tools.definitions.retrieval.document_inventory.KnowledgeBaseClient",
                new=_RecordingClient,
            ),
            patch(
                "retrieval_agent.tools.definitions.retrieval.document_inventory.get_metadata_store"
            ) as get_store,
        ):
            store = get_store.return_value
            store.is_initialized = True
            store.get_categories.return_value = ["Annual_Reports"]

            tool = create_document_inventory_tool(
                domain_id="emagine",
                description="emagine inventory",
                base_url="http://akb:8000",
            )
            await tool.ainvoke({"category": "annual_reports"})

        assert captured["category"] == "Annual_Reports"

    async def test_tool_name_follows_capability_pattern(self) -> None:
        """The tool name must match the ``<domain>_inventory_search``
        pattern so the loader's capability registration produces a
        stable id, and the agent's prompt cache hashes don't churn on
        a refactor."""
        tool = create_document_inventory_tool(
            domain_id="emagine",
            description="emagine inventory",
            base_url="http://akb:8000",
        )
        assert tool.name == "emagine_inventory_search"

    async def test_falls_through_to_akb_when_store_uninitialized(self) -> None:
        """When the metadata store hasn't initialised yet (early lifespan
        / unit tests bypassing startup), the tool must NOT short-circuit
        every category as 'unknown' — it falls through to AKB and lets
        the server validate. Production initialises the store at
        lifespan start, so this path is rare but must be robust."""
        captured: dict[str, Any] = {}

        class _RecordingClient:
            def __init__(self, *_args: Any, **_kwargs: Any) -> None:
                pass

            async def list_documents(self, **kwargs: Any) -> Success[dict[str, Any]]:
                captured.update(kwargs)
                return Success({"items": [], "total_count": 0})

            async def close(self) -> None:
                pass

        with (
            patch(
                "retrieval_agent.tools.definitions.retrieval.document_inventory.KnowledgeBaseClient",
                new=_RecordingClient,
            ),
            patch(
                "retrieval_agent.tools.definitions.retrieval.document_inventory.get_metadata_store"
            ) as get_store,
        ):
            store = get_store.return_value
            store.is_initialized = False
            store.get_categories = AsyncMock(side_effect=AssertionError("must not be called"))

            tool = create_document_inventory_tool(
                domain_id="emagine",
                description="emagine inventory",
                base_url="http://akb:8000",
            )
            await tool.ainvoke({"category": "annual_reports"})

        assert captured["category"] == "annual_reports"
