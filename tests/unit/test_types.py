"""Unit tests for core types."""


from retrieval_agent.core.types import (
    GenerationResult,
    RetrievalResult,
    failure,
    success,
)


class TestResultType:
    """Tests for the Result pattern implementation."""

    def test_success_is_success(self) -> None:
        """Success.is_success() should return True."""
        result = success("value")
        assert result.is_success() is True
        assert result.is_failure() is False

    def test_failure_is_failure(self) -> None:
        """Failure.is_failure() should return True."""
        result = failure("error")
        assert result.is_failure() is True
        assert result.is_success() is False

    def test_success_value_accessible(self) -> None:
        """Success should store and expose its value."""
        result = success(42)
        assert result.value == 42

    def test_failure_error_accessible(self) -> None:
        """Failure should store and expose its error."""
        result = failure("something went wrong")
        assert result.error == "something went wrong"

    def test_success_with_complex_type(self) -> None:
        """Success should work with complex types."""
        data = {"key": "value", "items": [1, 2, 3]}
        result = success(data)
        assert result.value == data

    def test_failure_with_exception(self) -> None:
        """Failure can store exception objects."""
        exc = ValueError("bad value")
        result = failure(exc)
        assert result.error == exc


class TestRetrievalResult:
    """Tests for RetrievalResult dataclass."""

    def test_creation_with_required_fields(self) -> None:
        """RetrievalResult should be creatable with required fields."""
        result = RetrievalResult(
            id="123",
            content="test content",
            score=0.85,
            source="weaviate",
        )

        assert result.id == "123"
        assert result.content == "test content"
        assert result.score == 0.85
        assert result.source == "weaviate"
        assert result.metadata == {}  # Default

    def test_creation_with_metadata(self) -> None:
        """RetrievalResult should accept metadata."""
        result = RetrievalResult(
            id="123",
            content="test",
            score=0.9,
            source="neo4j",
            metadata={"label": "Client", "properties": {"name": "Test"}},
        )

        assert result.metadata["label"] == "Client"

    def test_to_context_string(self) -> None:
        """to_context_string should format for LLM context."""
        result = RetrievalResult(
            id="abc-123",
            content="This is the content",
            score=0.9,
            source="weaviate",
        )

        context_str = result.to_context_string()
        assert "[weaviate:abc-123]" in context_str
        assert "This is the content" in context_str

    def test_rerank_score_default_is_none(self) -> None:
        """rerank_score should default to None."""
        result = RetrievalResult(
            id="123",
            content="test",
            score=0.8,
            source="weaviate",
        )
        assert result.rerank_score is None

    def test_rerank_score_can_be_set(self) -> None:
        """rerank_score should be settable."""
        result = RetrievalResult(
            id="123",
            content="test",
            score=0.8,
            source="weaviate",
            rerank_score=0.95,
        )
        assert result.rerank_score == 0.95

    def test_effective_score_returns_rerank_if_available(self) -> None:
        """effective_score should return rerank_score when available."""
        result = RetrievalResult(
            id="123",
            content="test",
            score=0.8,
            source="weaviate",
            rerank_score=0.95,
        )
        assert result.effective_score == 0.95

    def test_effective_score_falls_back_to_score(self) -> None:
        """effective_score should return score when rerank_score is None."""
        result = RetrievalResult(
            id="123",
            content="test",
            score=0.8,
            source="weaviate",
        )
        assert result.effective_score == 0.8


class TestGenerationResult:
    """Tests for GenerationResult dataclass."""

    def test_creation(self) -> None:
        """GenerationResult should store all fields."""
        result = GenerationResult(
            answer="The answer is 42",
            sources_used=["src1", "src2"],
            tokens_used=150,
            latency_ms=523.4,
        )

        assert result.answer == "The answer is 42"
        assert result.sources_used == ["src1", "src2"]
        assert result.tokens_used == 150
        assert result.latency_ms == 523.4

