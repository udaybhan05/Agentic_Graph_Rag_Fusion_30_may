"""Unit tests for SQL retrieval tool and loader integration."""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from retrieval_agent.tools.definitions.sql.sql_retrieval import (
    _format_response,
    _format_tabular_results,
    create_sql_retrieval_tool,
)


class TestSQLRetrievalToolFactory:
    """Tests for create_sql_retrieval_tool factory."""

    def test_creates_tool_with_correct_name(self):
        tool = create_sql_retrieval_tool(
            base_url="http://akb:8000",
            knowledge_base="emagine_rates",
            strategy_name="emagine_default",
        )
        assert tool.name == "rates_sql"

    def test_creates_tool_with_description(self):
        tool = create_sql_retrieval_tool(
            base_url="http://akb:8000",
            knowledge_base="emagine_rates",
            strategy_name="emagine_default",
            description="Custom description",
        )
        assert tool.description == "Custom description"

    def test_creates_tool_with_input_schema(self):
        tool = create_sql_retrieval_tool(
            base_url="http://akb:8000",
            knowledge_base="emagine_rates",
            strategy_name="emagine_default",
        )
        schema = tool.args_schema
        assert schema is not None
        fields = schema.model_fields
        assert "query" in fields
        assert len(fields) == 1


class TestFormatTabularResults:
    """Tests for _format_tabular_results helper."""

    def test_empty_rows_returns_empty_string(self):
        assert _format_tabular_results([]) == ""

    def test_single_row(self):
        rows = [{"role": "Java Developer", "country": "DE", "rate": 85}]
        result = _format_tabular_results(rows)
        assert "role" in result
        assert "Java Developer" in result
        assert "DE" in result
        assert "85" in result

    def test_multiple_rows(self):
        rows = [
            {"role": "Java Developer", "rate": 85},
            {"role": "Python Developer", "rate": 80},
        ]
        result = _format_tabular_results(rows)
        assert "Java Developer" in result
        assert "Python Developer" in result
        lines = result.strip().split("\n")
        assert len(lines) == 4  # header + separator + 2 data rows

    def test_truncates_at_max_rows(self):
        rows = [{"id": i, "val": f"row-{i}"} for i in range(100)]
        result = _format_tabular_results(rows, max_rows=10)
        assert "showing 10 of 100 rows" in result

    def test_no_truncation_message_within_limit(self):
        rows = [{"id": i} for i in range(5)]
        result = _format_tabular_results(rows, max_rows=10)
        assert "showing" not in result


class TestFormatResponse:
    """Tests for _format_response helper."""

    def test_formats_successful_response(self):
        data = {
            "resolution_method": "template",
            "confidence": 0.95,
            "sql_query": "SELECT role, rate FROM rates WHERE country='DE'",
            "answer": "The rate for Java Developer in Germany is 85 EUR/h.",
            "results": [{"role": "Java Developer", "rate": 85}],
            "row_count": 1,
        }
        result = _format_response(data)
        assert "SQL Query:" in result
        assert "Resolution: template" in result
        assert "Confidence: 0.95" in result
        assert "Row Count: 1" in result
        assert "Java Developer" in result
        assert "Answer:" in result

    def test_formats_response_without_results(self):
        data = {
            "resolution_method": "template",
            "confidence": 0.9,
            "sql_query": "SELECT COUNT(*) FROM rates",
            "answer": "There are 500 rate entries.",
            "results": [],
            "row_count": 0,
        }
        result = _format_response(data)
        assert "Row Count: 0" in result
        assert "returned 0 rows" in result
        assert "no matching data" in result

    def test_handles_missing_fields_gracefully(self):
        data = {}
        result = _format_response(data)
        assert "Resolution: unknown" in result
        assert "Confidence: 0" in result

    def test_uses_method_fallback_for_resolution(self):
        data = {"method": "builder", "confidence": 0.8}
        result = _format_response(data)
        assert "Resolution: builder" in result


class TestSQLRetrievalToolExecution:
    """Tests for the tool's async execution logic."""

    @pytest.mark.asyncio
    async def test_successful_query(self):
        tool = create_sql_retrieval_tool(
            base_url="http://akb:8000",
            knowledge_base="emagine_rates",
            strategy_name="emagine_default",
        )

        mock_response_data = {
            "resolution_method": "template",
            "confidence": 0.95,
            "sql_query": "SELECT role FROM rates",
            "answer": "Found 1 result.",
            "results": [{"role": "Java Developer"}],
            "row_count": 1,
        }

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = mock_response_data
        mock_resp.raise_for_status = MagicMock()

        mock_settings = MagicMock()
        mock_settings.tools.sql_retrieval.timeout_seconds = 30.0
        mock_settings.knowledge_base.proxy_secret = ""

        with (
            patch("httpx.AsyncClient") as mock_client_class,
            patch(
                "retrieval_agent.core.config.get_settings",
                return_value=mock_settings,
            ),
        ):
            mock_client = AsyncMock()
            mock_client.post.return_value = mock_resp
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client_class.return_value = mock_client

            result = await tool.ainvoke({"query": "Java developer rate in Germany"})

        assert "Java Developer" in result
        assert "Resolution: template" in result

    @pytest.mark.asyncio
    async def test_http_error_returns_json_error(self):
        tool = create_sql_retrieval_tool(
            base_url="http://akb:8000",
            knowledge_base="emagine_rates",
            strategy_name="emagine_default",
        )

        mock_settings = MagicMock()
        mock_settings.tools.sql_retrieval.timeout_seconds = 30.0
        mock_settings.knowledge_base.proxy_secret = ""

        mock_http_resp = MagicMock()
        mock_http_resp.status_code = 500
        mock_http_resp.text = "Internal Server Error"

        with (
            patch("httpx.AsyncClient") as mock_client_class,
            patch(
                "retrieval_agent.core.config.get_settings",
                return_value=mock_settings,
            ),
        ):
            mock_client = AsyncMock()
            mock_client.post.side_effect = httpx.HTTPStatusError(
                "Server Error",
                request=MagicMock(),
                response=mock_http_resp,
            )
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client_class.return_value = mock_client

            result = await tool.ainvoke({"query": "test query"})

        parsed = json.loads(result)
        assert "error" in parsed
        assert "500" in parsed["error"]

    @pytest.mark.asyncio
    async def test_connection_error_returns_json_error(self):
        tool = create_sql_retrieval_tool(
            base_url="http://akb:8000",
            knowledge_base="emagine_rates",
            strategy_name="emagine_default",
        )

        mock_settings = MagicMock()
        mock_settings.tools.sql_retrieval.timeout_seconds = 30.0
        mock_settings.knowledge_base.proxy_secret = ""

        with (
            patch("httpx.AsyncClient") as mock_client_class,
            patch(
                "retrieval_agent.core.config.get_settings",
                return_value=mock_settings,
            ),
        ):
            mock_client = AsyncMock()
            mock_client.post.side_effect = httpx.ConnectError("Connection refused")
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client_class.return_value = mock_client

            result = await tool.ainvoke({"query": "test query"})

        parsed = json.loads(result)
        assert "error" in parsed
        assert "ConnectError" in parsed["error"]

    @pytest.mark.asyncio
    async def test_unsupported_question(self):
        tool = create_sql_retrieval_tool(
            base_url="http://akb:8000",
            knowledge_base="emagine_rates",
            strategy_name="emagine_default",
        )

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "status": "unsupported",
            "message": "This question type is not supported.",
        }
        mock_resp.raise_for_status = MagicMock()

        mock_settings = MagicMock()
        mock_settings.tools.sql_retrieval.timeout_seconds = 30.0
        mock_settings.knowledge_base.proxy_secret = ""

        with (
            patch("httpx.AsyncClient") as mock_client_class,
            patch(
                "retrieval_agent.core.config.get_settings",
                return_value=mock_settings,
            ),
        ):
            mock_client = AsyncMock()
            mock_client.post.return_value = mock_resp
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client_class.return_value = mock_client

            result = await tool.ainvoke({"query": "What is the meaning of life?"})

        parsed = json.loads(result)
        assert parsed["status"] == "no_data"
        assert parsed["results"] == []
        assert "grounding_note" in parsed

    @pytest.mark.asyncio
    async def test_unsupported_question_via_422(self):
        """AKB returns 422 with FastAPI's ``detail`` key for unsupported questions."""
        tool = create_sql_retrieval_tool(
            base_url="http://akb:8000",
            knowledge_base="emagine_rates",
            strategy_name="emagine_default",
        )

        mock_resp = MagicMock()
        mock_resp.status_code = 422
        mock_resp.text = '{"detail":"no resolution found for question: What is the weather?"}'
        mock_resp.json.return_value = {
            "detail": "no resolution found for question: What is the weather?",
        }
        mock_resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            "422", request=MagicMock(), response=mock_resp
        )

        mock_settings = MagicMock()
        mock_settings.tools.sql_retrieval.timeout_seconds = 30.0
        mock_settings.knowledge_base.proxy_secret = ""

        with (
            patch("httpx.AsyncClient") as mock_client_class,
            patch(
                "retrieval_agent.core.config.get_settings",
                return_value=mock_settings,
            ),
        ):
            mock_client = AsyncMock()
            mock_client.post.return_value = mock_resp
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client_class.return_value = mock_client

            result = await tool.ainvoke({"query": "What is the weather?"})

        parsed = json.loads(result)
        assert parsed["status"] == "no_data"
        assert "no resolution found" in parsed["message"]
        assert "grounding_note" in parsed
        assert parsed["results"] == []

    @pytest.mark.asyncio
    async def test_unsupported_422_fallback_to_message_key(self):
        """Fallback: 422 body with ``message`` instead of ``detail``."""
        tool = create_sql_retrieval_tool(
            base_url="http://akb:8000",
            knowledge_base="emagine_rates",
            strategy_name="emagine_default",
        )

        mock_resp = MagicMock()
        mock_resp.status_code = 422
        mock_resp.text = '{"message":"unsupported query type"}'
        mock_resp.json.return_value = {"message": "unsupported query type"}
        mock_resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            "422", request=MagicMock(), response=mock_resp
        )

        mock_settings = MagicMock()
        mock_settings.tools.sql_retrieval.timeout_seconds = 30.0
        mock_settings.knowledge_base.proxy_secret = ""

        with (
            patch("httpx.AsyncClient") as mock_client_class,
            patch(
                "retrieval_agent.core.config.get_settings",
                return_value=mock_settings,
            ),
        ):
            mock_client = AsyncMock()
            mock_client.post.return_value = mock_resp
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client_class.return_value = mock_client

            result = await tool.ainvoke({"query": "random"})

        parsed = json.loads(result)
        assert parsed["status"] == "no_data"
        assert parsed["message"] == "unsupported query type"
        assert "grounding_note" in parsed
        assert parsed["results"] == []

    @pytest.mark.asyncio
    async def test_proxy_secret_injected_in_headers(self):
        tool = create_sql_retrieval_tool(
            base_url="http://proxy:8001",
            knowledge_base="emagine_rates",
            strategy_name="emagine_default",
        )

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "resolution_method": "template",
            "confidence": 0.9,
            "results": [],
            "row_count": 0,
        }
        mock_resp.raise_for_status = MagicMock()

        mock_settings = MagicMock()
        mock_settings.tools.sql_retrieval.timeout_seconds = 30.0
        mock_settings.knowledge_base.proxy_secret = "test-secret-123"

        with (
            patch("httpx.AsyncClient") as mock_client_class,
            patch(
                "retrieval_agent.core.config.get_settings",
                return_value=mock_settings,
            ),
        ):
            mock_client = AsyncMock()
            mock_client.post.return_value = mock_resp
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client_class.return_value = mock_client

            await tool.ainvoke({"query": "test"})

            call_kwargs = mock_client.post.call_args
            headers = call_kwargs.kwargs.get("headers") or call_kwargs[1].get("headers", {})
            assert headers["X-Proxy-Secret"] == "test-secret-123"
            assert headers["X-DeepBE-Secret"] == "test-secret-123"


