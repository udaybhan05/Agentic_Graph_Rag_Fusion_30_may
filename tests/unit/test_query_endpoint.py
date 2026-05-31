"""Unit tests for query endpoint exception handling.

Tests the error handling and security measures in the query API.
"""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import litellm.exceptions
import pytest
from fastapi import HTTPException
from langchain_core.messages import AIMessage, HumanMessage

from retrieval_agent.api.models import QueryRequest
from retrieval_agent.api.routes.query import _resolve_tools_for_request, query
from retrieval_agent.tools.registry.models import ToolCategory


@pytest.fixture
def mock_response():
    """Create a mock FastAPI Response object."""
    return MagicMock(headers={})


@asynccontextmanager
async def mock_trace_context(*args, **kwargs):
    """Mock async context manager for with_trace_context."""
    yield


class TestQueryExceptionHandling:
    """Tests for query endpoint exception handling."""

    @pytest.fixture
    def mock_query_request(self):
        """Create a mock query request."""
        return QueryRequest(
            query="test query",
            include_sources=False,
        )

    @pytest.mark.asyncio
    async def test_handles_auth_error(self, mock_query_request, mock_response):
        """Should return 503 for LLM authentication errors."""
        with (
            patch("retrieval_agent.api.routes.query.get_graph") as mock_get_graph,
            patch(
                "retrieval_agent.api.routes.query.with_trace_context",
                side_effect=mock_trace_context,
            ),
            patch("retrieval_agent.api.routes.query.set_span_attributes"),
        ):
            mock_graph = AsyncMock()
            mock_graph.ainvoke = AsyncMock(
                side_effect=litellm.exceptions.AuthenticationError(
                    message="Invalid API key",
                    llm_provider="openai",
                    model="gpt-4",
                )
            )
            mock_get_graph.return_value = mock_graph

            with pytest.raises(HTTPException) as exc_info:
                await query(mock_query_request, mock_response)

            assert exc_info.value.status_code == 503
            assert "authentication failed" in exc_info.value.detail.lower()

    @pytest.mark.asyncio
    async def test_handles_rate_limit_error(self, mock_query_request, mock_response):
        """Should return 429 for LLM rate limit errors."""
        with (
            patch("retrieval_agent.api.routes.query.get_graph") as mock_get_graph,
            patch(
                "retrieval_agent.api.routes.query.with_trace_context",
                side_effect=mock_trace_context,
            ),
            patch("retrieval_agent.api.routes.query.set_span_attributes"),
        ):
            mock_graph = AsyncMock()
            mock_graph.ainvoke = AsyncMock(
                side_effect=litellm.exceptions.RateLimitError(
                    message="Rate limit exceeded",
                    llm_provider="openai",
                    model="gpt-4",
                )
            )
            mock_get_graph.return_value = mock_graph

            with pytest.raises(HTTPException) as exc_info:
                await query(mock_query_request, mock_response)

            assert exc_info.value.status_code == 429
            assert "rate limit" in exc_info.value.detail.lower()

    @pytest.mark.asyncio
    async def test_handles_connection_error(self, mock_query_request, mock_response):
        """Should return 503 for knowledge base connection errors."""
        with (
            patch("retrieval_agent.api.routes.query.get_graph") as mock_get_graph,
            patch(
                "retrieval_agent.api.routes.query.with_trace_context",
                side_effect=mock_trace_context,
            ),
            patch("retrieval_agent.api.routes.query.set_span_attributes"),
        ):
            mock_graph = AsyncMock()
            mock_graph.ainvoke = AsyncMock(
                side_effect=httpx.ConnectError("Connection refused")
            )
            mock_get_graph.return_value = mock_graph

            with pytest.raises(HTTPException) as exc_info:
                await query(mock_query_request, mock_response)

            assert exc_info.value.status_code == 503
            assert "unavailable" in exc_info.value.detail.lower()

    @pytest.mark.asyncio
    async def test_handles_timeout_error(self, mock_query_request, mock_response):
        """Should return 503 for timeout errors."""
        with (
            patch("retrieval_agent.api.routes.query.get_graph") as mock_get_graph,
            patch(
                "retrieval_agent.api.routes.query.with_trace_context",
                side_effect=mock_trace_context,
            ),
            patch("retrieval_agent.api.routes.query.set_span_attributes"),
        ):
            mock_graph = AsyncMock()
            mock_graph.ainvoke = AsyncMock(
                side_effect=httpx.TimeoutException("Request timed out")
            )
            mock_get_graph.return_value = mock_graph

            with pytest.raises(HTTPException) as exc_info:
                await query(mock_query_request, mock_response)

            assert exc_info.value.status_code == 503
            assert "unavailable" in exc_info.value.detail.lower()

    @pytest.mark.asyncio
    async def test_generic_error_returns_safe_message(self, mock_query_request, mock_response):
        """Should return generic message for unexpected errors (no internal details)."""
        with (
            patch("retrieval_agent.api.routes.query.get_graph") as mock_get_graph,
            patch(
                "retrieval_agent.api.routes.query.with_trace_context",
                side_effect=mock_trace_context,
            ),
            patch("retrieval_agent.api.routes.query.set_span_attributes"),
        ):
            mock_graph = AsyncMock()
            mock_graph.ainvoke = AsyncMock(
                side_effect=RuntimeError("Database password: secret123")
            )
            mock_get_graph.return_value = mock_graph

            with pytest.raises(HTTPException) as exc_info:
                await query(mock_query_request, mock_response)

            assert exc_info.value.status_code == 500
            assert "secret" not in exc_info.value.detail.lower()
            assert "password" not in exc_info.value.detail.lower()
            assert "internal server error" in exc_info.value.detail.lower()

    @pytest.mark.asyncio
    async def test_error_does_not_expose_stack_trace(self, mock_query_request, mock_response):
        """Error responses should not expose stack traces."""
        with (
            patch("retrieval_agent.api.routes.query.get_graph") as mock_get_graph,
            patch(
                "retrieval_agent.api.routes.query.with_trace_context",
                side_effect=mock_trace_context,
            ),
            patch("retrieval_agent.api.routes.query.set_span_attributes"),
        ):
            mock_graph = AsyncMock()
            mock_graph.ainvoke = AsyncMock(
                side_effect=ValueError("Traceback (most recent call last)")
            )
            mock_get_graph.return_value = mock_graph

            with pytest.raises(HTTPException) as exc_info:
                await query(mock_query_request, mock_response)

            assert exc_info.value.status_code == 500
            assert "traceback" not in exc_info.value.detail.lower()
            assert "internal server error" in exc_info.value.detail.lower()


class TestQuerySuccessScenarios:
    """Tests for successful query execution."""

    @pytest.fixture
    def mock_query_request(self):
        """Create a mock query request."""
        return QueryRequest(
            query="What is the capital of France?",
            include_sources=True,
        )

    @pytest.mark.asyncio
    async def test_successful_query_returns_answer(self, mock_query_request, mock_response):
        """Successful query should return generated answer."""
        with (
            patch("retrieval_agent.api.routes.query.get_graph") as mock_get_graph,
            patch(
                "retrieval_agent.api.routes.query.with_trace_context",
                side_effect=mock_trace_context,
            ),
            patch("retrieval_agent.api.routes.query.set_span_attributes"),
        ):
            mock_graph = AsyncMock()
            mock_graph.ainvoke = AsyncMock(
                return_value={
                    "errors": [],
                    "messages": [
                        HumanMessage(content="What is the capital of France?"),
                        AIMessage(content="Paris is the capital of France."),
                    ],
                }
            )
            mock_get_graph.return_value = mock_graph

            response = await query(mock_query_request, mock_response)

            assert response.answer == "Paris is the capital of France."

    @pytest.mark.asyncio
    async def test_query_without_answer_returns_fallback(self, mock_query_request, mock_response):
        """Query without answer should return fallback message."""
        with (
            patch("retrieval_agent.api.routes.query.get_graph") as mock_get_graph,
            patch(
                "retrieval_agent.api.routes.query.with_trace_context",
                side_effect=mock_trace_context,
            ),
            patch("retrieval_agent.api.routes.query.set_span_attributes"),
        ):
            mock_graph = AsyncMock()
            mock_graph.ainvoke = AsyncMock(
                return_value={
                    "errors": ["LLM timeout"],
                    "messages": [
                        HumanMessage(content="What is the capital of France?"),
                    ],
                }
            )
            mock_get_graph.return_value = mock_graph

            response = await query(mock_query_request, mock_response)

            assert "Unable to generate answer" in response.answer
            assert "LLM timeout" in response.answer


class TestQueryToolResolution:
    """Tests for runtime tool resolution behavior in /query."""

    def test_none_tools_auto_enables_visible_tools(self) -> None:
        """When tools is None, route should auto-enable visible tools.

        analyze_and_plan is internal=True but domain="" so it IS visible.
        A domain sub-capability (internal=True, domain="emagine") is hidden.
        """
        request = QueryRequest(query="test query")

        mock_registry = MagicMock()
        mock_registry.list_all.return_value = [
            MagicMock(
                id="emagine_vector_search",
                internal=False,
                domain="emagine",
                is_visible_to_frontend=True,
                category=ToolCategory.RETRIEVAL,
            ),
            MagicMock(
                id="date_time",
                internal=False,
                domain="",
                is_visible_to_frontend=True,
                category=ToolCategory.UTILITY,
            ),
            MagicMock(
                id="analyze_and_plan",
                internal=True,
                domain="",
                is_visible_to_frontend=True,
                category=ToolCategory.UTILITY,
            ),
            MagicMock(
                id="emagine_sql_search",
                internal=True,
                domain="emagine",
                is_visible_to_frontend=False,
                category=ToolCategory.RETRIEVAL,
            ),
        ]

        with patch(
            "retrieval_agent.api.routes.query.get_tool_registry",
            return_value=mock_registry,
        ):
            resolved = _resolve_tools_for_request(request)

        assert resolved == [
            {"name": "emagine_vector_search", "enabled": True},
            {"name": "date_time", "enabled": True},
            {"name": "analyze_and_plan", "enabled": True},
        ]

    def test_explicit_empty_tools_stays_direct_mode(self) -> None:
        """Explicit [] means caller intentionally wants no tools."""
        request = QueryRequest(query="test query", tools=[])
        resolved = _resolve_tools_for_request(request)
        assert resolved == []

    def test_personal_tool_enabled_only_when_query_requests_it(self) -> None:
        """Personal tools should not be auto-enabled for generic enterprise queries."""
        generic_request = QueryRequest(query="show latest emagine rates")
        personal_request = QueryRequest(query="search my documents for emagine rates")

        mock_registry = MagicMock()
        mock_registry.list_all.return_value = [
            MagicMock(
                id="emagine_vector_search",
                internal=False,
                domain="emagine",
                is_visible_to_frontend=True,
                category=ToolCategory.RETRIEVAL,
            ),
            MagicMock(
                id="personal_rag",
                internal=False,
                domain="",
                is_visible_to_frontend=True,
                category=ToolCategory.PERSONAL,
            ),
            MagicMock(
                id="date_time",
                internal=False,
                domain="",
                is_visible_to_frontend=True,
                category=ToolCategory.UTILITY,
            ),
        ]

        with patch(
            "retrieval_agent.api.routes.query.get_tool_registry",
            return_value=mock_registry,
        ):
            generic_tools = _resolve_tools_for_request(generic_request)
            personal_tools = _resolve_tools_for_request(personal_request)

        assert {"name": "personal_rag", "enabled": True} not in generic_tools
        assert {"name": "personal_rag", "enabled": True} in personal_tools
