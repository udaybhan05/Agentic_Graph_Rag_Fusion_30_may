"""Unit tests for PerplexityClient."""

from unittest.mock import AsyncMock, patch

import httpx
import pytest

from retrieval_agent.tools.definitions.web_search._perplexity_client import (
    _THINK_RE,
    PerplexityClient,
    get_perplexity_client,
)


@pytest.fixture
def client():
    return PerplexityClient(api_key="test-key-123")


@pytest.fixture(autouse=True)
def _reset_singleton():
    """Reset the singleton between tests."""
    import retrieval_agent.tools.definitions.web_search._perplexity_client as mod

    mod._client_instance = None
    yield
    mod._client_instance = None


class TestPerplexityClientInit:
    def test_auth_header_set(self, client):
        assert client._http.headers["Authorization"] == "Bearer test-key-123"

    def test_content_type_header(self, client):
        assert client._http.headers["Content-Type"] == "application/json"

    def test_base_url(self, client):
        assert str(client._http.base_url) == "https://api.perplexity.ai"


class TestPerplexityClientComplete:
    @pytest.fixture
    def mock_response_data(self):
        return {
            "choices": [{"message": {"content": "Answer with [1] citation"}}],
            "citations": ["https://example.com/1"],
            "search_results": [
                {"title": "Example", "url": "https://example.com/1", "snippet": "..."}
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 20},
        }

    @pytest.mark.asyncio
    async def test_successful_request(self, client, mock_response_data):
        mock_resp = httpx.Response(200, json=mock_response_data)
        with patch.object(client._http, "post", new_callable=AsyncMock, return_value=mock_resp):
            result = await client.complete(model="sonar", query="test query")

        assert isinstance(result, dict)
        assert result["answer"] == "Answer with [1] citation"
        assert result["citations"] == ["https://example.com/1"]
        assert result["usage"]["prompt_tokens"] == 10

    @pytest.mark.asyncio
    async def test_request_format(self, client, mock_response_data):
        mock_resp = httpx.Response(200, json=mock_response_data)
        mock_post = AsyncMock(return_value=mock_resp)
        with patch.object(client._http, "post", mock_post):
            await client.complete(model="sonar", query="test query", timeout=10.0)

        call_kwargs = mock_post.call_args
        assert call_kwargs[0][0] == "/v1/sonar"
        payload = call_kwargs[1]["json"]
        assert payload["model"] == "sonar"
        assert payload["messages"][0]["role"] == "system"
        assert payload["messages"][1] == {"role": "user", "content": "test query"}
        assert payload["web_search_options"]["search_context_size"] == "medium"
        assert call_kwargs[1]["timeout"] == 10.0

    @pytest.mark.asyncio
    async def test_auth_error_401(self, client):
        mock_resp = httpx.Response(401, json={"error": "unauthorized"})
        with patch.object(client._http, "post", new_callable=AsyncMock, return_value=mock_resp):
            result = await client.complete(model="sonar", query="test")

        assert isinstance(result, str)
        assert "Authentication failed" in result

    @pytest.mark.asyncio
    async def test_rate_limit_429(self, client):
        mock_resp = httpx.Response(429, json={"error": "rate limited"})
        with patch.object(client._http, "post", new_callable=AsyncMock, return_value=mock_resp):
            result = await client.complete(model="sonar", query="test")

        assert isinstance(result, str)
        assert "Rate limited" in result

    @pytest.mark.asyncio
    async def test_server_error_500(self, client):
        mock_resp = httpx.Response(500, json={"error": "internal"})
        with patch.object(client._http, "post", new_callable=AsyncMock, return_value=mock_resp):
            result = await client.complete(model="sonar", query="test")

        assert isinstance(result, str)
        assert "Service unavailable" in result

    @pytest.mark.asyncio
    async def test_timeout_error(self, client):
        with patch.object(
            client._http,
            "post",
            new_callable=AsyncMock,
            side_effect=httpx.TimeoutException("timeout"),
        ):
            result = await client.complete(model="sonar", query="test", timeout=10.0)

        assert isinstance(result, str)
        assert "timed out" in result

    @pytest.mark.asyncio
    async def test_http_error(self, client):
        with patch.object(
            client._http, "post", new_callable=AsyncMock, side_effect=httpx.ConnectError("refused")
        ):
            result = await client.complete(model="sonar", query="test")

        assert isinstance(result, str)
        assert "Service unavailable" in result


class TestThinkBlockStripping:
    def test_think_regex_strips_blocks(self):
        text = "<think>internal reasoning here</think>The actual answer."
        assert _THINK_RE.sub("", text).strip() == "The actual answer."

    def test_think_regex_multiline(self):
        text = "<think>\nline1\nline2\n</think>\nAnswer text."
        assert _THINK_RE.sub("", text).strip() == "Answer text."

    def test_no_think_blocks(self):
        text = "Just a normal answer."
        assert _THINK_RE.sub("", text).strip() == "Just a normal answer."

    def test_parse_response_strips_think(self):
        data = {
            "choices": [{"message": {"content": "<think>reasoning</think>Clean answer."}}],
            "citations": [],
            "search_results": [],
            "usage": {},
        }
        result = PerplexityClient._parse_response(data)
        assert result["answer"] == "Clean answer."


class TestParseResponseEdgeCases:
    def test_empty_choices(self):
        data = {"choices": [], "citations": [], "search_results": [], "usage": {}}
        result = PerplexityClient._parse_response(data)
        assert result["answer"] == ""

    def test_missing_message_key(self):
        data = {"choices": [{}], "citations": [], "search_results": [], "usage": {}}
        result = PerplexityClient._parse_response(data)
        assert result["answer"] == ""

    def test_missing_content_key(self):
        data = {"choices": [{"message": {}}], "citations": [], "search_results": [], "usage": {}}
        result = PerplexityClient._parse_response(data)
        assert result["answer"] == ""

    def test_message_not_dict(self):
        data = {
            "choices": [{"message": "not a dict"}],
            "citations": [],
            "search_results": [],
            "usage": {},
        }
        result = PerplexityClient._parse_response(data)
        assert result["answer"] == ""


class TestCompleteStream:
    """Tests for the streaming complete_stream() method."""

    @staticmethod
    def _mock_stream_response(status_code, lines):
        """Build an async context manager that mimics httpx.stream()."""
        import contextlib

        async def _aiter_lines():
            for line in lines:
                yield line

        mock_resp = AsyncMock()
        mock_resp.status_code = status_code
        mock_resp.aiter_lines = _aiter_lines

        @contextlib.asynccontextmanager
        async def _stream(*args, **kwargs):
            yield mock_resp

        return _stream

    @pytest.mark.asyncio
    async def test_successful_streaming(self, client):
        sse_lines = [
            'data: {"choices":[{"delta":{"content":"Hello "}}]}',
            'data: {"choices":[{"delta":{"content":"world"}}]}',
            'data: {"choices":[{"delta":{}}],"citations":["https://example.com"],"usage":{"prompt_tokens":5}}',
            "data: [DONE]",
        ]
        with patch.object(
            client._http, "stream", side_effect=self._mock_stream_response(200, sse_lines)
        ):
            result = await client.complete_stream(model="sonar-deep-research", query="test")

        assert isinstance(result, dict)
        assert result["answer"] == "Hello world"
        assert result["citations"] == ["https://example.com"]
        assert result["usage"]["prompt_tokens"] == 5

    @pytest.mark.asyncio
    async def test_streaming_timeout(self, client):
        with patch.object(
            client._http, "stream", side_effect=httpx.TimeoutException("read timed out")
        ):
            result = await client.complete_stream(
                model="sonar-deep-research", query="test", timeout=300.0
            )

        assert isinstance(result, str)
        assert "timed out" in result

    @pytest.mark.asyncio
    async def test_streaming_server_error(self, client):
        with patch.object(client._http, "stream", side_effect=self._mock_stream_response(500, [])):
            result = await client.complete_stream(model="sonar-deep-research", query="test")

        assert isinstance(result, str)
        assert "Service unavailable" in result

    @pytest.mark.asyncio
    async def test_streaming_auth_error(self, client):
        with patch.object(client._http, "stream", side_effect=self._mock_stream_response(401, [])):
            result = await client.complete_stream(model="sonar-deep-research", query="test")

        assert isinstance(result, str)
        assert "Authentication failed" in result

    @pytest.mark.asyncio
    async def test_streaming_strips_think_blocks(self, client):
        sse_lines = [
            'data: {"choices":[{"delta":{"content":"<think>reasoning</think>Clean answer."}}]}',
            "data: [DONE]",
        ]
        with patch.object(
            client._http, "stream", side_effect=self._mock_stream_response(200, sse_lines)
        ):
            result = await client.complete_stream(model="sonar-deep-research", query="test")

        assert isinstance(result, dict)
        assert result["answer"] == "Clean answer."

    @pytest.mark.asyncio
    async def test_streaming_http_error(self, client):
        with patch.object(client._http, "stream", side_effect=httpx.ConnectError("refused")):
            result = await client.complete_stream(model="sonar-deep-research", query="test")

        assert isinstance(result, str)
        assert "Service unavailable" in result

    @pytest.mark.asyncio
    async def test_streaming_payload_has_stream_true(self, client):
        """Verify the payload includes stream: true."""
        sse_lines = [
            'data: {"choices":[{"delta":{"content":"ok"}}]}',
            "data: [DONE]",
        ]
        captured_kwargs: dict = {}

        _original = self._mock_stream_response(200, sse_lines)

        def _capturing_stream(*args, **kwargs):
            captured_kwargs.update(kwargs)
            return _original(*args, **kwargs)

        with patch.object(client._http, "stream", side_effect=_capturing_stream):
            await client.complete_stream(model="sonar-deep-research", query="test", timeout=300.0)

        payload = captured_kwargs["json"]
        assert payload["stream"] is True
        assert payload["model"] == "sonar-deep-research"


class TestStreamingReasoningCallback:
    """Tests for on_reasoning_step callback during concise streaming."""

    @staticmethod
    def _mock_stream_response(status_code, lines):
        import contextlib

        async def _aiter_lines():
            for line in lines:
                yield line

        mock_resp = AsyncMock()
        mock_resp.status_code = status_code
        mock_resp.aiter_lines = _aiter_lines

        @contextlib.asynccontextmanager
        async def _stream(*args, **kwargs):
            yield mock_resp

        return _stream

    @pytest.mark.asyncio
    async def test_chat_reasoning_fires_callback(self, client):
        """Intermediate chat.reasoning events invoke the callback with thought + keywords."""
        sse_lines = [
            'data: {"object":"chat.reasoning","choices":[{"delta":{"reasoning_steps":[{"thought":"Searching for AI regulations...","type":"web_search","web_search":{"search_keywords":["EU AI Act 2026"],"search_results":[]}}]}}]}',
            'data: {"object":"chat.reasoning.done","search_results":[{"url":"https://example.com"}],"choices":[{"message":{"role":"assistant","content":""}}]}',
            'data: {"object":"chat.completion.chunk","choices":[{"delta":{"content":"The answer."}}]}',
            "data: [DONE]",
        ]
        calls: list[tuple[str, list[str]]] = []

        async def _on_step(thought: str, keywords: list[str]) -> None:
            calls.append((thought, keywords))

        with patch.object(
            client._http, "stream", side_effect=self._mock_stream_response(200, sse_lines)
        ):
            result = await client.complete_stream(
                model="sonar-pro",
                query="test",
                stream_mode="concise",
                on_reasoning_step=_on_step,
            )

        assert isinstance(result, dict)
        assert result["answer"] == "The answer."
        assert len(calls) == 2
        # First call: intermediate reasoning
        assert calls[0][0] == "Searching for AI regulations..."
        assert calls[0][1] == ["EU AI Act 2026"]
        # Second call: reasoning.done fallback
        assert "Found 1 sources" in calls[1][0]

    @pytest.mark.asyncio
    async def test_chat_reasoning_done_captures_search_results(self, client):
        """chat.reasoning.done populates search_results even if callback fails."""
        sse_lines = [
            'data: {"object":"chat.reasoning.done","search_results":[{"url":"https://a.com"},{"url":"https://b.com"}],"choices":[{"message":{"role":"assistant","content":""}}]}',
            'data: {"object":"chat.completion.chunk","choices":[{"delta":{"content":"Answer."}}]}',
            "data: [DONE]",
        ]

        async def _failing_callback(thought: str, keywords: list[str]) -> None:
            raise RuntimeError("callback boom")

        with patch.object(
            client._http, "stream", side_effect=self._mock_stream_response(200, sse_lines)
        ):
            result = await client.complete_stream(
                model="sonar-pro",
                query="test",
                stream_mode="concise",
                on_reasoning_step=_failing_callback,
            )

        assert isinstance(result, dict)
        assert result["answer"] == "Answer."
        assert len(result["search_results"]) == 2

    @pytest.mark.asyncio
    async def test_no_callback_skips_reasoning_events(self, client):
        """Without on_reasoning_step, reasoning events are ignored and content works."""
        sse_lines = [
            'data: {"object":"chat.reasoning","choices":[{"delta":{"reasoning_steps":[{"thought":"thinking...","type":"web_search","web_search":{"search_keywords":["test"],"search_results":[]}}]}}]}',
            'data: {"object":"chat.reasoning.done","search_results":[],"choices":[{"message":{"role":"assistant","content":""}}]}',
            'data: {"object":"chat.completion.chunk","choices":[{"delta":{"content":"Result."}}]}',
            "data: [DONE]",
        ]
        with patch.object(
            client._http, "stream", side_effect=self._mock_stream_response(200, sse_lines)
        ):
            result = await client.complete_stream(
                model="sonar-pro",
                query="test",
                stream_mode="concise",
                on_reasoning_step=None,
            )

        assert isinstance(result, dict)
        assert result["answer"] == "Result."

    @pytest.mark.asyncio
    async def test_search_type_in_payload(self, client):
        """search_type is included in web_search_options when set."""
        sse_lines = [
            'data: {"choices":[{"delta":{"content":"ok"}}]}',
            "data: [DONE]",
        ]
        captured_kwargs: dict = {}
        _original = self._mock_stream_response(200, sse_lines)

        def _capturing_stream(*args, **kwargs):
            captured_kwargs.update(kwargs)
            return _original(*args, **kwargs)

        with patch.object(client._http, "stream", side_effect=_capturing_stream):
            await client.complete_stream(model="sonar-pro", query="test", search_type="pro")

        payload = captured_kwargs["json"]
        assert payload["web_search_options"]["search_type"] == "pro"

    @pytest.mark.asyncio
    async def test_concise_stream_mode_in_payload(self, client):
        """stream_mode=concise is included in the payload."""
        sse_lines = [
            'data: {"choices":[{"delta":{"content":"ok"}}]}',
            "data: [DONE]",
        ]
        captured_kwargs: dict = {}
        _original = self._mock_stream_response(200, sse_lines)

        def _capturing_stream(*args, **kwargs):
            captured_kwargs.update(kwargs)
            return _original(*args, **kwargs)

        with patch.object(client._http, "stream", side_effect=_capturing_stream):
            await client.complete_stream(model="sonar-pro", query="test", stream_mode="concise")

        payload = captured_kwargs["json"]
        assert payload["stream_mode"] == "concise"


class TestSingleton:
    def test_returns_same_instance(self):
        c1 = get_perplexity_client("key-1")
        c2 = get_perplexity_client("key-1")
        assert c1 is c2

    def test_returns_instance(self):
        c = get_perplexity_client("key-1")
        assert isinstance(c, PerplexityClient)
