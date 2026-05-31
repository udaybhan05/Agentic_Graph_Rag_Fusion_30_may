"""Unit tests for Neo4j tool response mapping."""

import pytest

from retrieval_agent.core.types import Success
from retrieval_agent.tools.neo4j_search import neo4j_cypher_search, neo4j_fulltext_search


class _FakeClient:
    """Simple stub for KnowledgeBaseClient.search_neo4j."""

    def __init__(self, payload: dict) -> None:
        self._payload = payload

    async def search_neo4j(
        self,
        query: str | None = None,
        mode: str = "fulltext",
        limit: int = 10,
        cypher: str | None = None,
        debug_metadata: bool = True,
    ) -> Success[dict]:
        del query, mode, limit, cypher, debug_metadata
        return Success(self._payload)


@pytest.mark.asyncio
async def test_cypher_mapping_uses_raw_columns_when_legacy_fields_missing() -> None:
    client = _FakeClient(
        {
            "results": [
                {
                    "raw_columns": {
                        "id": "employee-1",
                        "name": "Marcel",
                        "role": "Director",
                        "score": 0.77,
                    }
                }
            ],
            "metadata": {"mode_used": "cypher"},
        }
    )

    result = await neo4j_cypher_search("MATCH (n) RETURN n", client, limit=5)

    assert result.is_success()
    assert len(result.value) == 1
    row = result.value[0]
    assert row.id == "employee-1"
    assert row.score == 0.77
    assert "name: Marcel" in row.content
    assert row.metadata["raw_columns"]["role"] == "Director"


@pytest.mark.asyncio
async def test_fulltext_mapping_reads_content_score_from_raw_columns() -> None:
    client = _FakeClient(
        {
            "results": [
                {
                    "raw_columns": {
                        "node_id": "chunk-42",
                        "content": "Rate card for Germany",
                        "relevance_score": 0.93,
                        "document_id": "doc-1",
                    }
                }
            ],
            "metadata": {"mode_used": "fulltext"},
        }
    )

    result = await neo4j_fulltext_search("germany rates", client, limit=3)

    assert result.is_success()
    row = result.value[0]
    assert row.id == "chunk-42"
    assert row.content == "Rate card for Germany"
    assert row.score == 0.93
    assert row.metadata["document_id"] == "doc-1"
    assert row.metadata["raw_columns"]["node_id"] == "chunk-42"


@pytest.mark.asyncio
async def test_top_level_fields_take_precedence_over_raw_columns() -> None:
    client = _FakeClient(
        {
            "results": [
                {
                    "node_id": "top-level-id",
                    "content": "Top level content",
                    "relevance_score": 0.5,
                    "raw_columns": {
                        "node_id": "raw-id",
                        "content": "Raw columns content",
                        "relevance_score": 0.1,
                    },
                    "metadata": {"source_hint": "legacy"},
                }
            ],
            "metadata": {"mode_used": "fulltext"},
        }
    )

    result = await neo4j_fulltext_search("query", client, limit=1)

    assert result.is_success()
    row = result.value[0]
    assert row.id == "top-level-id"
    assert row.content == "Top level content"
    assert row.score == 0.5
    assert row.metadata["source_hint"] == "legacy"
    assert row.metadata["raw_columns"]["node_id"] == "raw-id"
