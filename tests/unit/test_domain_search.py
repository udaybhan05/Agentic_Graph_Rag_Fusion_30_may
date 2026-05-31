"""Unit tests for domain search behavior."""

from unittest.mock import AsyncMock, patch

import pytest

from retrieval_agent.core.types import RetrievalResult, Success
from retrieval_agent.tools.definitions._metadata import extract_document_title
from retrieval_agent.tools.definitions.retrieval import domain_search as domain_search_module
from retrieval_agent.tools.definitions.retrieval.domain_search import (
    _format_results_as_numbered_text,
    _populate_missing_document_titles,
    create_domain_search_tool,
)


class TestDomainSearchExecution:
    """Behavior tests for vector-focused domain search."""

    def test_domain_search_module_has_no_neo4j_fulltext_dependency(self) -> None:
        assert not hasattr(domain_search_module, "neo4j_fulltext_search")

    @pytest.mark.asyncio
    async def test_domain_search_caps_wallclock_at_10_seconds(self) -> None:
        """Vector search returns sub-second on a healthy AKB. Anything past
        a few seconds is upstream degradation, so the wall-clock cap is
        tightened to 10s (vs the 30s default the graph_search tool uses).
        Failing fast lets the agent's reflection loop adapt instead of
        burning 30s × N parallel calls on a stuck KB pod.
        """
        captured: dict[str, float] = {}

        async def _fake_with_wallclock(coro_factory, *, tool_name, timeout_seconds, log_extra=None):
            captured["timeout_seconds"] = timeout_seconds
            captured["tool_name"] = tool_name
            return "stubbed"

        tool = create_domain_search_tool(
            domain_id="emagine",
            description="Emagine docs",
            base_url="http://akb:8000",
        )

        with patch(
            "retrieval_agent.tools.definitions.retrieval.domain_search.with_wallclock",
            new=_fake_with_wallclock,
        ):
            await tool.ainvoke({"query": "anything", "limit": 1})

        assert captured["timeout_seconds"] == 10.0
        assert captured["tool_name"] == "emagine_vector_search"

    @pytest.mark.asyncio
    async def test_domain_search_uses_weaviate_only(self) -> None:
        tool = create_domain_search_tool(
            domain_id="emagine",
            description="Emagine docs",
            base_url="http://akb:8000",
            available_categories=["annual_reports"],
        )

        with patch(
            "retrieval_agent.tools.definitions.retrieval.domain_search.weaviate_hybrid_search",
            new=AsyncMock(
                return_value=Success(
                    [
                        RetrievalResult(
                            id="doc-1",
                            content="Annual report passage",
                            score=0.91,
                            source="weaviate",
                            metadata={},
                        )
                    ]
                )
            ),
        ) as mock_weaviate:
            result = await tool.ainvoke(
                {"query": "revenue trend", "limit": 5, "category": "annual_reports"}
            )

        assert mock_weaviate.await_count == 1
        assert "Source: weaviate" in result
        assert "Category filter applied: annual_reports" in result

    def test_formats_document_title_from_metadata(self) -> None:
        results = [
            RetrievalResult(
                id="doc-1_chunk_0",
                content="Annual report passage",
                score=0.91,
                source="weaviate",
                metadata={"document_name": "ProData Consult A/S Annual Report 2018.pdf"},
            )
        ]

        rendered = _format_results_as_numbered_text(results, errors=[], domain_id="emagine")

        assert "DocumentTitle: ProData Consult A/S Annual Report 2018" in rendered

    def test_extract_document_title_from_nested_filename_path(self) -> None:
        metadata = {
            "document_metadata": {
                "source_path": "/mnt/docs/finance/FY_2019_statement.pdf",
            }
        }

        title = extract_document_title(metadata)

        assert title == "FY_2019_statement"

    @pytest.mark.asyncio
    async def test_populates_document_title_from_document_details(self) -> None:
        results = [
            RetrievalResult(
                id="doc-1_chunk_0",
                content="Annual report passage",
                score=0.91,
                source="weaviate",
                metadata={"document_id": "doc-1"},
            )
        ]

        class _FakeClient:
            async def get_document(self, document_id: str) -> Success[dict[str, str]]:
                assert document_id == "doc-1"
                return Success({"filename": "Quarterly_Update_Q4_2026.pdf"})

        await _populate_missing_document_titles(results, _FakeClient(), "emagine")

        assert results[0].metadata["document_title"] == "Quarterly_Update_Q4_2026"

    @pytest.mark.asyncio
    async def test_keeps_existing_document_title_without_lookup(self) -> None:
        results = [
            RetrievalResult(
                id="doc-1_chunk_0",
                content="Annual report passage",
                score=0.91,
                source="weaviate",
                metadata={
                    "document_id": "doc-1",
                    "document_title": "Already Present Title",
                },
            )
        ]

        class _FakeClient:
            calls = 0

            async def get_document(self, document_id: str) -> Success[dict[str, str]]:
                self.calls += 1
                return Success({"filename": "Should_Not_Be_Used.pdf"})

        client = _FakeClient()
        await _populate_missing_document_titles(results, client, "emagine")

        assert results[0].metadata["document_title"] == "Already Present Title"
        assert client.calls == 0

    @pytest.mark.asyncio
    async def test_skips_invalid_document_ids(self) -> None:
        """Document IDs containing path-traversal chars must be skipped."""
        results = [
            RetrievalResult(
                id="doc-x_chunk_0",
                content="content",
                score=0.8,
                source="weaviate",
                metadata={"document_id": "../../admin/secrets"},
            )
        ]

        class _FakeClient:
            calls = 0

            async def get_document(self, document_id: str) -> Success[dict[str, str]]:
                self.calls += 1
                return Success({"filename": "Should_Not_Be_Used.pdf"})

        client = _FakeClient()
        await _populate_missing_document_titles(results, client, "emagine")

        assert client.calls == 0
        assert "document_title" not in results[0].metadata

    @pytest.mark.asyncio
    async def test_caps_lookups_at_max(self) -> None:
        """At most _MAX_TITLE_LOOKUPS unique IDs are fetched."""
        from retrieval_agent.tools.definitions.retrieval.domain_search import _MAX_TITLE_LOOKUPS

        results = [
            RetrievalResult(
                id=f"doc-{i}_chunk_0",
                content="content",
                score=0.8,
                source="weaviate",
                metadata={"document_id": f"doc{i}"},
            )
            for i in range(_MAX_TITLE_LOOKUPS + 5)
        ]

        class _FakeClient:
            calls = 0

            async def get_document(self, document_id: str) -> Success[dict[str, str]]:
                _FakeClient.calls += 1
                return Success({"filename": f"{document_id}.pdf"})

        client = _FakeClient()
        await _populate_missing_document_titles(results, client, "emagine")

        assert client.calls == _MAX_TITLE_LOOKUPS
