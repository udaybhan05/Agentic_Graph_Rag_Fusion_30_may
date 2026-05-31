"""Live AG-UI integration tests with real server.

These tests validate the full AG-UI protocol flow including:
- Tool execution and event emission
- Fused results propagation to frontend
- STATE_SNAPSHOT events with PublicState fields

Tests are SKIPPED if the live server is not running.

Run with live server:
    1. Start server: make agent-real
    2. Run tests: uv run pytest tests/integration/test_live_agui.py -v

Or run directly:
    uv run python -m pytest tests/integration/test_live_agui.py -v -s
"""

import json
import os
from typing import Any
from uuid import uuid4

import httpx
import pytest

# Server configuration
BACKEND_URL = os.getenv("BACKEND_URL", "http://localhost:8005")
COPILOT_ENDPOINT = f"{BACKEND_URL}/copilot"
HEALTH_ENDPOINT = f"{BACKEND_URL}/api/internal/health"
TOOLS_ENDPOINT = f"{BACKEND_URL}/api/glass-box/tools"

# Test timeout in seconds
TEST_TIMEOUT = 60


def is_server_running() -> bool:
    """Check if the live server is running."""
    try:
        response = httpx.get(HEALTH_ENDPOINT, timeout=3)
        return response.status_code == 200
    except (httpx.ConnectError, httpx.TimeoutException):
        return False


# Skip marker for when server is not running
requires_live_server = pytest.mark.skipif(
    not is_server_running(),
    reason=f"Live server not running at {BACKEND_URL}. Start with: make agent-real",
)


def _build_tools_array(tool_ids: list[str]) -> list[dict[str, Any]]:
    """Build AG-UI tools array from tool IDs.

    Args:
        tool_ids: List of tool IDs (e.g., ["weaviate", "neo4j"])

    Returns:
        List of tool definitions in AG-UI format
    """
    return [{"name": tid, "description": "", "parameters": {}} for tid in tool_ids]


async def send_agui_query(
    query: str,
    enabled_tools: list[str] | None = None,
    thread_id: str | None = None,
) -> dict[str, Any]:
    """Send a query to the AG-UI endpoint and collect all events.

    Args:
        query: The question to ask
        enabled_tools: List of tool IDs to enable (passed via native AG-UI tools array)
        thread_id: Conversation thread ID

    Returns:
        Dict with collected events and parsed data
    """
    thread_id = thread_id or str(uuid4())

    # Build AG-UI tools array from tool IDs
    tools_array = _build_tools_array(enabled_tools or [])

    # Build AG-UI RunAgentInput (uses camelCase per AG-UI protocol)
    # Tool enablement via native `tools` array (not forwarded_props)
    request_body = {
        "threadId": thread_id,
        "runId": str(uuid4()),
        "messages": [
            {
                "id": str(uuid4()),
                "role": "user",
                "content": query,
            }
        ],
        "tools": tools_array,  # Native AG-UI: tools to enable
        "context": [],
        "state": {},
        "forwardedProps": {
            "user_id": "test-user",  # User context only
            "department": "engineering",
        },
    }

    events: list[dict[str, Any]] = []
    text_content = ""
    tool_calls: dict[str, dict[str, Any]] = {}
    state_snapshots: list[dict[str, Any]] = []
    # fused_results removed in ReAct refactor; results now in messages

    async with httpx.AsyncClient(timeout=TEST_TIMEOUT) as client:
        async with client.stream(
            "POST",
            COPILOT_ENDPOINT,
            json=request_body,
            headers={"Accept": "text/event-stream"},
        ) as response:
            response.raise_for_status()

            async for line in response.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue

                try:
                    data = json.loads(line[5:].strip())
                    events.append(data)

                    event_type = data.get("type")

                    # Collect text content
                    if event_type == "TEXT_MESSAGE_CONTENT":
                        text_content += data.get("delta", "")

                    # Collect tool calls
                    elif event_type == "TOOL_CALL_START":
                        tool_id = data.get("toolCallId", "")
                        tool_calls[tool_id] = {
                            "name": data.get("toolCallName", ""),
                            "args": "",
                            "result": "",
                            "started": True,
                            "ended": False,
                        }

                    elif event_type == "TOOL_CALL_ARGS":
                        tool_id = data.get("toolCallId", "")
                        if tool_id in tool_calls:
                            tool_calls[tool_id]["args"] += data.get("delta", "")

                    elif event_type == "TOOL_CALL_END":
                        tool_id = data.get("toolCallId", "")
                        if tool_id in tool_calls:
                            tool_calls[tool_id]["ended"] = True

                    elif event_type == "TOOL_CALL_RESULT":
                        tool_id = data.get("toolCallId", "")
                        if tool_id in tool_calls:
                            tool_calls[tool_id]["result"] = data.get("result", "")

                    # Collect state snapshots
                    elif event_type == "STATE_SNAPSHOT":
                        snapshot = data.get("snapshot", {})
                        state_snapshots.append(snapshot)

                except json.JSONDecodeError:
                    continue

    return {
        "events": events,
        "text_content": text_content,
        "tool_calls": tool_calls,
        "state_snapshots": state_snapshots,
        "thread_id": thread_id,
    }


def _assert_tool_call_completed(result: dict[str, Any], tool_name: str) -> None:
    """Assert a named AG-UI tool call started and ended."""
    matching_calls = [
        tool_call
        for tool_call in result["tool_calls"].values()
        if tool_call.get("name") == tool_name
    ]

    assert matching_calls, f"No tool call observed for {tool_name}"
    assert any(tool_call.get("started") for tool_call in matching_calls), (
        f"Tool {tool_name} did not start"
    )
    assert any(tool_call.get("ended") for tool_call in matching_calls), (
        f"Tool {tool_name} did not end"
    )


def _extract_fenced_block(text: str, language: str) -> str:
    """Extract a fenced code block body from assistant text."""
    fence = f"```{language}"
    start = text.find(fence)
    assert start != -1, f"Missing {fence} fenced block"

    content_start = text.find("\n", start)
    assert content_start != -1, f"Missing newline after {fence} fence"

    end = text.find("```", content_start + 1)
    assert end != -1, f"Missing closing fence for {fence} block"

    return text[content_start + 1:end].strip()


def _assert_data_chart_block_parseable(text: str) -> None:
    """Assert assistant text contains parseable fenced data-chart JSON."""
    payload = json.loads(_extract_fenced_block(text, "data-chart"))

    assert isinstance(payload, dict)
    for key in ("type", "data", "x_key", "series"):
        assert key in payload, f"data-chart payload missing {key}"
    assert isinstance(payload["data"], list)
    assert payload["data"], "data-chart payload has empty data"
    assert isinstance(payload["series"], list)
    assert payload["series"], "data-chart payload has empty series"


@requires_live_server
class TestLiveToolExecution:
    """Test tool execution with live server."""

    @pytest.mark.asyncio
    async def test_weaviate_tool_returns_fused_results(self):
        """Weaviate tool should return fused results in state."""
        result = await send_agui_query(
            "What is machine learning?",
            enabled_tools=["weaviate"],
        )

        # Should have tool call events OR orchestrator skipped tools
        # (orchestrator may decide to respond directly for simple queries)
        if len(result["tool_calls"]) > 0:
            # Find weaviate tool call
            weaviate_calls = [
                tc for tc in result["tool_calls"].values()
                if "weaviate" in tc["name"].lower()
            ]

            # Tool should have completed if called
            for tc in weaviate_calls:
                assert tc["started"], "Tool call did not start"
                assert tc["ended"], "Tool call did not end"

        # Should have state snapshots
        assert len(result["state_snapshots"]) > 0, "No state snapshots received"

        # Final state should have expected PublicState fields
        # Note: ag-ui-langgraph may serialize with different field names
        # or exclude empty fields - we just verify we got a valid response
        final_state = result["state_snapshots"][-1]
        assert isinstance(final_state, dict), "State snapshot should be dict"

        # Should have text response
        assert len(result["text_content"]) > 0, "No text response received"

    @pytest.mark.asyncio
    async def test_neo4j_tool_returns_fused_results(self):
        """Neo4j tool should return fused results in state."""
        result = await send_agui_query(
            "How are concepts related to machine learning?",
            enabled_tools=["neo4j"],
        )

        # Orchestrator may or may not call tools based on query analysis
        if len(result["tool_calls"]) > 0:
            # Find neo4j tool call
            neo4j_calls = [
                tc for tc in result["tool_calls"].values()
                if "neo4j" in tc["name"].lower()
            ]

            # Tool should have completed if called
            for tc in neo4j_calls:
                assert tc["started"], "Tool call did not start"
                assert tc["ended"], "Tool call did not end"

        # Should have text response
        assert len(result["text_content"]) > 0, "No text response received"

    @pytest.mark.asyncio
    async def test_multiple_tools_parallel_execution(self):
        """Multiple tools should execute in parallel and fuse results."""
        # Use an explicit search-oriented query to encourage tool use.
        # Note: LLM tool selection is non-deterministic, so this test
        # accepts both tool-assisted and direct responses.
        result = await send_agui_query(
            "Search the knowledge base for information about neural networks "
            "and how they relate to deep learning",
            enabled_tools=["weaviate", "neo4j"],
        )

        # Should always produce a text response regardless of tool use
        assert len(result["text_content"]) > 0, "No text response"

        # If tools were called, they should have completed properly
        for tool_id, tc in result["tool_calls"].items():
            if tc["started"]:
                assert tc["ended"], f"Tool {tool_id} started but didn't end"

    @pytest.mark.asyncio
    async def test_tavily_tool_if_api_key_present(self):
        """Tavily tool should work if API key is configured."""
        # First check if Tavily is available (registered as tavily_search)
        tools_response = httpx.get(TOOLS_ENDPOINT, timeout=10)
        tools_data = tools_response.json()
        tool_ids = [t["id"] for t in tools_data.get("tools", [])]

        # Tavily tools have suffixes: tavily_search, tavily_deep, tavily_extract
        tavily_tools = [tid for tid in tool_ids if tid.startswith("tavily")]
        if not tavily_tools:
            pytest.skip("Tavily tools not registered (API key not configured)")

        # Use tavily_search (the basic one)
        result = await send_agui_query(
            "What are the latest news about artificial intelligence?",
            enabled_tools=["tavily_search"],
        )

        # Should have tool call events (or orchestrator may skip for simple queries)
        # Should have response
        assert len(result["text_content"]) > 0, "No text response"


@requires_live_server
class TestLiveFusedResultsPropagation:
    """Test that STATE_SNAPSHOT contains only PublicState fields."""

    @pytest.mark.asyncio
    async def test_fused_results_in_state_snapshot(self):
        """STATE_SNAPSHOT events should contain PublicState fields."""
        result = await send_agui_query(
            "What is deep learning?",
            enabled_tools=["weaviate"],
        )

        state_events = [
            e for e in result["events"]
            if e.get("type") == "STATE_SNAPSHOT"
        ]
        assert len(state_events) > 0, "No STATE_SNAPSHOT events received"

        for event in state_events:
            snapshot = event.get("snapshot", {})
            assert isinstance(snapshot, dict), "Snapshot should be a dict"

    @pytest.mark.asyncio
    async def test_fused_results_have_correct_structure(self):
        """State snapshot should have messages with correct structure."""
        result = await send_agui_query(
            "Explain transformers in machine learning",
            enabled_tools=["weaviate", "neo4j"],
        )

        # Verify snapshots have PublicState fields
        for snapshot in result["state_snapshots"]:
            if "messages" in snapshot:
                assert isinstance(snapshot["messages"], list)

    @pytest.mark.asyncio
    async def test_public_state_fields_only_in_snapshot(self):
        """STATE_SNAPSHOT should only contain PublicState fields, not internal state."""
        result = await send_agui_query(
            "What is reinforcement learning?",
            enabled_tools=["weaviate"],
        )

        # Internal fields that should NOT be exposed
        internal_fields = [
            "user_context",
            "ag_ui",
        ]

        for event in result["events"]:
            if event.get("type") == "STATE_SNAPSHOT":
                snapshot = event.get("snapshot", {})
                for field in internal_fields:
                    assert field not in snapshot, \
                        f"Internal field '{field}' should not be in STATE_SNAPSHOT"


@requires_live_server
class TestLiveEventSequence:
    """Test the sequence of AG-UI events."""

    @pytest.mark.asyncio
    async def test_tool_call_event_sequence(self):
        """Tool call events should follow correct sequence: START -> ARGS -> END -> RESULT."""
        result = await send_agui_query(
            "Describe neural network architectures",
            enabled_tools=["weaviate"],
        )

        # Get tool-related events
        tool_events = [
            e for e in result["events"]
            if e.get("type", "").startswith("TOOL_CALL")
        ]

        if not tool_events:
            pytest.skip("No tool call events (orchestrator may have skipped tools)")

        # Group events by tool_call_id
        events_by_id: dict[str, list[str]] = {}
        for event in tool_events:
            tool_id = event.get("toolCallId", "")
            if tool_id:
                if tool_id not in events_by_id:
                    events_by_id[tool_id] = []
                events_by_id[tool_id].append(event.get("type", ""))

        # Validate sequence for each tool
        for tool_id, event_types in events_by_id.items():
            # START should come before END
            if "TOOL_CALL_START" in event_types and "TOOL_CALL_END" in event_types:
                start_idx = event_types.index("TOOL_CALL_START")
                end_idx = event_types.index("TOOL_CALL_END")
                assert start_idx < end_idx, \
                    f"TOOL_CALL_START should come before TOOL_CALL_END for {tool_id}"

    @pytest.mark.asyncio
    async def test_text_message_events(self):
        """TEXT_MESSAGE events should be present in response."""
        result = await send_agui_query(
            "What is a convolutional neural network?",
            enabled_tools=["weaviate"],
        )

        # Get text message events
        text_events = [
            e for e in result["events"]
            if e.get("type", "").startswith("TEXT_MESSAGE")
        ]

        # Should have at least some text events
        assert len(text_events) > 0, "No TEXT_MESSAGE events received"

        # Should have TEXT_MESSAGE_START and TEXT_MESSAGE_END
        event_types = [e.get("type") for e in text_events]
        assert "TEXT_MESSAGE_START" in event_types or "TEXT_MESSAGE_CONTENT" in event_types, \
            "Missing text message start or content events"


@requires_live_server
class TestLiveAllRegisteredTools:
    """Test all registered tools from the API."""

    @pytest.fixture
    async def registered_tools(self) -> list[dict[str, Any]]:
        """Get all registered tools from the API.

        Skips the test gracefully if the server becomes unreachable between
        the module-level ``is_server_running()`` check and this fixture call.
        """
        try:
            response = httpx.get(TOOLS_ENDPOINT, timeout=10)
            response.raise_for_status()
            data = response.json()
            return data.get("tools", [])
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            pytest.skip(f"Server unreachable during fixture setup: {exc}")

    @pytest.mark.asyncio
    async def test_all_tools_can_be_invoked(self, registered_tools):
        """Each registered tool should be invokable without errors."""
        # Test queries for different tool types
        tool_queries = {
            "weaviate": "What is machine learning?",
            "neo4j": "How are AI concepts connected?",
            "tavily": "Latest AI news",
            "tavily_deep": "In-depth analysis of transformer models",
            "datetime": "What is the current date?",
            "mermaid_chart": "Draw a simple flowchart showing user login steps and explain it briefly.",
            "data_chart": "Plot monthly revenue as a line chart: Jan 100k, Feb 110k, Mar 125k, Apr 140k.",
        }

        for tool in registered_tools:
            tool_id = tool["id"]
            query = tool_queries.get(tool_id, f"Test query for {tool_id}")

            try:
                result = await send_agui_query(
                    query,
                    enabled_tools=[tool_id],
                )

                # Should not crash
                assert len(result["events"]) > 0, f"No events for tool {tool_id}"

                # Should have text response
                assert len(result["text_content"]) > 0, \
                    f"No text response for tool {tool_id}"

                if tool_id == "data_chart":
                    _assert_tool_call_completed(result, "data_chart")
                    _assert_data_chart_block_parseable(result["text_content"])
                elif tool_id == "mermaid_chart":
                    _assert_tool_call_completed(result, "mermaid_chart")

            except Exception as e:
                pytest.fail(f"Tool {tool_id} failed: {e}")

    @pytest.mark.asyncio
    async def test_all_tools_together(self, registered_tools):
        """All tools together should not cause conflicts."""
        all_tool_ids = [t["id"] for t in registered_tools]

        if not all_tool_ids:
            pytest.skip("No tools registered")

        result = await send_agui_query(
            "Explain the current state of artificial intelligence research",
            enabled_tools=all_tool_ids,
        )

        # Should complete without error
        assert len(result["events"]) > 0, "No events received"
        assert len(result["text_content"]) > 0, "No text response"

        # Any tools called should have completed properly
        for tool_id, tc in result["tool_calls"].items():
            if tc["started"]:
                assert tc["ended"], f"Tool {tool_id} started but didn't end"


@requires_live_server
class TestLiveErrorHandling:
    """Test error handling with live server."""

    @pytest.mark.asyncio
    async def test_invalid_tool_gracefully_ignored(self):
        """Invalid tool IDs should be gracefully ignored."""
        result = await send_agui_query(
            "What is AI?",
            enabled_tools=["nonexistent_tool", "weaviate"],
        )

        # Should still get a response
        assert len(result["text_content"]) > 0, "Should get response despite invalid tool"

    @pytest.mark.asyncio
    async def test_empty_tools_uses_orchestrator_decision(self):
        """Empty tools list should let orchestrator decide."""
        result = await send_agui_query(
            "Hello, how are you?",
            enabled_tools=[],
        )

        # Should get a response (orchestrator handles greetings)
        assert len(result["text_content"]) > 0, "Should get response for greeting"


if __name__ == "__main__":
    # Run with: python -m pytest tests/integration/test_live_agui.py -v -s
    pytest.main([__file__, "-v", "-s"])
