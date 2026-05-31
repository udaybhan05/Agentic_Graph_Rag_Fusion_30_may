"""Unit tests for API request/response models."""

import pytest
from pydantic import ValidationError

from retrieval_agent.api.models import (
    ConfigResponse,
    HealthStatus,
    QueryMetadata,
    QueryRequest,
    QueryResponse,
    SourceInfo,
    UserContext,
)


class TestUserContext:
    """Tests for UserContext model."""

    def test_creation(self) -> None:
        """UserContext should store all fields."""
        ctx = UserContext(user_id="user-123", department="legal_dept", role="admin")

        assert ctx.user_id == "user-123"
        assert ctx.department == "legal_dept"
        assert ctx.role == "admin"

    def test_optional_fields(self) -> None:
        """All fields should be optional."""
        ctx = UserContext()

        assert ctx.user_id is None
        assert ctx.department is None
        assert ctx.role is None


class TestQueryRequest:
    """Tests for QueryRequest model."""

    def test_valid_request(self) -> None:
        """Valid request should be accepted."""
        request = QueryRequest(query="What is a billing plan?")

        assert request.query == "What is a billing plan?"
        assert request.limit == 10  # Default
        assert request.include_sources is True  # Default

    def test_custom_parameters(self) -> None:
        """Custom parameters should be accepted."""
        request = QueryRequest(
            query="Test query",
            limit=20,
            include_sources=False,
        )

        assert request.limit == 20
        assert request.include_sources is False

    def test_with_user_context(self) -> None:
        """Request with user context should be accepted."""
        request = QueryRequest(
            query="Test query",
            user_context=UserContext(user_id="user-1", department="legal"),
        )

        assert request.user_context is not None
        assert request.user_context.user_id == "user-1"
        assert request.user_context.department == "legal"

    def test_with_tools(self) -> None:
        """Request with tools should be accepted."""
        request = QueryRequest(
            query="Test query",
            tools=[
                {"name": "legal", "description": "Legal KB", "parameters": {}},
                {"name": "date_time", "description": "Current time", "parameters": {}},
            ],
        )

        assert request.tools is not None
        assert len(request.tools) == 2

    def test_empty_query_rejected(self) -> None:
        """Empty query should be rejected."""
        with pytest.raises(ValidationError):
            QueryRequest(query="")

    def test_limit_bounds(self) -> None:
        """Limit must be between 1 and 100."""
        QueryRequest(query="test", limit=1)
        QueryRequest(query="test", limit=100)

        with pytest.raises(ValidationError):
            QueryRequest(query="test", limit=0)

        with pytest.raises(ValidationError):
            QueryRequest(query="test", limit=101)

    def test_no_tools_defaults_to_none(self) -> None:
        """Without tools, defaults to None (route resolves tools at runtime)."""
        request = QueryRequest(query="hello")
        assert request.tools is None


class TestSourceInfo:
    """Tests for SourceInfo model."""

    def test_creation(self) -> None:
        """SourceInfo should store all fields."""
        source = SourceInfo(
            ref=1,
            id="chunk-123",
            content="This is some content",
            source="legal",
            score=0.85,
            metadata={"data_source": "legal", "retrieval_method": "weaviate"},
        )

        assert source.ref == 1
        assert source.id == "chunk-123"
        assert source.content == "This is some content"
        assert source.source == "legal"
        assert source.score == 0.85
        assert source.metadata["data_source"] == "legal"


class TestQueryMetadata:
    """Tests for QueryMetadata model."""

    def test_creation(self) -> None:
        """QueryMetadata should store all fields."""
        metadata = QueryMetadata(
            total_latency_ms=1500.5,
            generation_latency_ms=1200.3,
            tokens_used=150,
            retrieval_counts={"fused": 10},
        )

        assert metadata.total_latency_ms == 1500.5
        assert metadata.generation_latency_ms == 1200.3
        assert metadata.tokens_used == 150
        assert metadata.retrieval_counts["fused"] == 10


class TestQueryResponse:
    """Tests for QueryResponse model."""

    def test_creation(self) -> None:
        """QueryResponse should store all fields."""
        response = QueryResponse(
            answer="The answer is 42",
            conversation_id="conv-abc123",
            sources=[
                SourceInfo(
                    ref=1,
                    id="src-1",
                    content="Content",
                    source="legal",
                    score=0.9,
                )
            ],
            metadata=QueryMetadata(
                total_latency_ms=1000,
                generation_latency_ms=800,
                tokens_used=100,
                retrieval_counts={"fused": 5},
            ),
            errors=[],
        )

        assert response.answer == "The answer is 42"
        assert response.conversation_id == "conv-abc123"
        assert len(response.sources) == 1
        assert response.metadata.tokens_used == 100
        assert response.errors == []

    def test_conversation_id_required(self) -> None:
        """conversation_id is required."""
        with pytest.raises(ValidationError):
            QueryResponse(
                answer="Test",
                sources=[],
                metadata=QueryMetadata(
                    total_latency_ms=100,
                    generation_latency_ms=80,
                    tokens_used=10,
                    retrieval_counts={"fused": 0},
                ),
            )


class TestHealthStatus:
    """Tests for HealthStatus model."""

    def test_healthy_status(self) -> None:
        """HealthStatus with healthy status."""
        status = HealthStatus(
            status="healthy",
            agent={"status": "running"},
            knowledge_base={"connected": True},
        )

        assert status.status == "healthy"
        assert status.timestamp is not None


class TestConfigResponse:
    """Tests for ConfigResponse model."""

    def test_creation(self) -> None:
        """ConfigResponse should store all fields."""
        config = ConfigResponse(
            generation_provider="vertexai",
            generation_model="gemini-2.5-flash",
            fusion_strategy="rrf",
            fusion_top_k=10,
            enabled_domains=["legal", "bids"],
        )

        assert config.generation_provider == "vertexai"
        assert config.enabled_domains == ["legal", "bids"]
