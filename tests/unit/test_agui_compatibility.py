"""AG-UI compatibility tests for the native tool calling (ReAct) architecture.

These tests validate:
1. Event filtering in ContextAwareLangGraphAgent
2. agui_tool_wrapper emits correct custom events
3. ToolNode integration with native tool calls
4. Regression prevention for raw output crashes
"""

from unittest.mock import MagicMock, patch

import pytest
from langchain_core.messages import ToolMessage

from retrieval_agent.graph.nodes.reflect import CHECKPOINT_MSG_NAME
from retrieval_agent.graph.subgraphs.agui_wrapper import agui_tool_wrapper
from retrieval_agent.tools.registry import (
    reset_tool_registry,
)


@pytest.fixture(autouse=True)
def reset_all_caches():
    """Reset global caches before and after each test."""
    reset_tool_registry()
    yield
    reset_tool_registry()


# =============================================================================
# TEST 1: Event Filter Validation
# =============================================================================


class TestEventFilter:
    """Validate the _handle_single_event filter catches all raw outputs."""

    @pytest.mark.asyncio
    async def test_filters_raw_list_output(self):
        """Filter skips on_tool_end events with raw list outputs."""
        from retrieval_agent.api.routes.copilot import ContextAwareLangGraphAgent

        agent = ContextAwareLangGraphAgent(name="test", graph=MagicMock())

        raw_event = {
            "event": "on_tool_end",
            "data": {"output": [{"id": "1", "content": "result"}]},
        }

        results = []
        async for result in agent._handle_single_event(raw_event, {}):
            results.append(result)

        assert len(results) == 0

    @pytest.mark.asyncio
    async def test_filters_raw_dict_output(self):
        """Filter skips on_tool_end events with raw dict outputs."""
        from retrieval_agent.api.routes.copilot import ContextAwareLangGraphAgent

        agent = ContextAwareLangGraphAgent(name="test", graph=MagicMock())

        raw_event = {
            "event": "on_tool_end",
            "data": {"output": {"temperature": 72, "unit": "F"}},
        }

        results = []
        async for result in agent._handle_single_event(raw_event, {}):
            results.append(result)

        assert len(results) == 0

    @pytest.mark.asyncio
    async def test_filters_raw_string_output(self):
        """Filter skips on_tool_end events with raw string outputs."""
        from retrieval_agent.api.routes.copilot import ContextAwareLangGraphAgent

        agent = ContextAwareLangGraphAgent(name="test", graph=MagicMock())

        raw_event = {
            "event": "on_tool_end",
            "data": {"output": "Just a plain string result"},
        }

        results = []
        async for result in agent._handle_single_event(raw_event, {}):
            results.append(result)

        assert len(results) == 0

    @pytest.mark.asyncio
    async def test_passes_toolmessage_output(self):
        """Filter passes on_tool_end events with ToolMessage outputs."""
        from retrieval_agent.api.routes.copilot import ContextAwareLangGraphAgent

        agent = ContextAwareLangGraphAgent(name="test", graph=MagicMock())

        tool_msg = ToolMessage(
            content="result",
            tool_call_id="call_abc123",
            name="test_tool",
        )

        toolmessage_event = {
            "event": "on_tool_end",
            "data": {"output": tool_msg},
        }

        async def mock_parent_handler(self, event, state):
            yield "processed"

        with patch.object(
            agent.__class__.__bases__[0],
            "_handle_single_event",
            mock_parent_handler,
        ):
            results = []
            async for result in agent._handle_single_event(toolmessage_event, {}):
                results.append(result)

            assert len(results) == 1
            assert results[0] == "processed"

    @pytest.mark.asyncio
    async def test_passes_non_tool_events(self):
        """Filter passes all non-on_tool_end events unchanged."""
        from retrieval_agent.api.routes.copilot import ContextAwareLangGraphAgent

        agent = ContextAwareLangGraphAgent(name="test", graph=MagicMock())

        other_events = [
            {"event": "on_chat_model_stream", "data": {"chunk": "hello"}},
            {"event": "on_chain_start", "data": {}},
            {"event": "on_custom_event", "data": {"name": "test"}},
        ]

        async def mock_parent_handler(self, event, state):
            yield f"passed_{event['event']}"

        for event in other_events:
            with patch.object(
                agent.__class__.__bases__[0],
                "_handle_single_event",
                mock_parent_handler,
            ):
                results = []
                async for result in agent._handle_single_event(event, {}):
                    results.append(result)

                assert len(results) == 1
                assert results[0] == f"passed_{event['event']}"


# =============================================================================
# TEST 2: AGUI Wrapper Validation
# =============================================================================


class TestAguiWrapper:
    """Validate agui_tool_wrapper emits correct events."""

    @pytest.mark.asyncio
    async def test_emits_all_four_events(self):
        """Wrapper emits start, args, end, result events."""
        emitted = []

        async def capture(name, data):
            emitted.append((name, data))

        mock_request = MagicMock()
        mock_request.tool_call = {
            "id": "call_xyz789",
            "name": "tavily_search",
            "args": {"query": "test query"},
        }

        async def mock_execute(req):
            return ToolMessage(
                content="result",
                tool_call_id="call_xyz789",
                name="tavily_search",
            )

        with patch(
            "retrieval_agent.graph.subgraphs.agui_wrapper.adispatch_custom_event",
            side_effect=capture,
        ):
            await agui_tool_wrapper(mock_request, mock_execute)

        event_names = [e[0] for e in emitted]
        assert event_names == [
            "tool_call_start",
            "tool_call_args",
            "tool_call_end",
            "tool_call_result",
        ]

    @pytest.mark.asyncio
    async def test_propagates_tool_call_id_in_events(self):
        """All emitted events contain the correct tool_call_id."""
        emitted = []

        async def capture(name, data):
            emitted.append((name, data))

        mock_request = MagicMock()
        mock_request.tool_call = {
            "id": "call_propagate_test",
            "name": "date_time",
            "args": {"timezone": "UTC"},
        }

        async def mock_execute(req):
            return ToolMessage(
                content="ok",
                tool_call_id="call_propagate_test",
                name="date_time",
            )

        with patch(
            "retrieval_agent.graph.subgraphs.agui_wrapper.adispatch_custom_event",
            side_effect=capture,
        ):
            await agui_tool_wrapper(mock_request, mock_execute)

        for name, data in emitted:
            assert data["tool_call_id"] == "call_propagate_test", f"{name} has wrong id"

    @pytest.mark.asyncio
    async def test_result_preview_truncation(self):
        """Result preview is truncated to max length."""
        emitted = []

        async def capture(name, data):
            emitted.append((name, data))

        mock_request = MagicMock()
        mock_request.tool_call = {
            "id": "call_trunc",
            "name": "tool",
            "args": {},
        }

        long_content = "x" * 1000

        async def mock_execute(req):
            return ToolMessage(
                content=long_content,
                tool_call_id="call_trunc",
                name="tool",
            )

        with patch(
            "retrieval_agent.graph.subgraphs.agui_wrapper.adispatch_custom_event",
            side_effect=capture,
        ):
            await agui_tool_wrapper(mock_request, mock_execute)

        result_events = [e for e in emitted if e[0] == "tool_call_result"]
        assert len(result_events) == 1
        assert len(result_events[0][1]["result"]) == 500  # RESULT_PREVIEW_MAX_LENGTH


# =============================================================================
# TEST 3: ContextVar Integration
# =============================================================================


class TestContextVarIntegration:
    """Validate ContextVar propagation for request-scoped data."""

    def test_user_id_contextvar(self):
        """user_id ContextVar set/get works."""
        from retrieval_agent.context.request_context import (
            get_current_user_id,
            set_current_user_id,
        )

        set_current_user_id("user-123")
        assert get_current_user_id() == "user-123"
        set_current_user_id("")  # cleanup

    def test_personal_rag_doc_ids_contextvar(self):
        """personal_rag_doc_ids ContextVar set/get works with typed list."""
        from retrieval_agent.context.request_context import (
            get_personal_rag_doc_ids,
            set_personal_rag_doc_ids,
        )

        set_personal_rag_doc_ids(["doc-abc", "doc-def"])
        assert get_personal_rag_doc_ids() == ["doc-abc", "doc-def"]
        set_personal_rag_doc_ids(None)  # cleanup

    def test_default_values(self):
        """ContextVars have sensible defaults."""
        from retrieval_agent.context.request_context import (
            get_current_user_id,
            get_personal_rag_doc_ids,
            set_current_user_id,
            set_personal_rag_doc_ids,
        )

        set_current_user_id("")
        set_personal_rag_doc_ids(None)

        assert get_current_user_id() == ""
        assert get_personal_rag_doc_ids() is None


# =============================================================================
# TEST 4: Snapshot Content Normalization
# =============================================================================


class TestSnapshotContentNormalization:
    """Prevent invalid multimodal blocks from leaking into MESSAGES_SNAPSHOT."""

    def test_messages_snapshot_converts_agui_image_to_binary(self):
        """Python AG-UI image parts are down-converted for older FE clients."""
        from ag_ui.core import EventType, MessagesSnapshotEvent
        from ag_ui.core.types import UserMessage

        from retrieval_agent.api.routes.copilot import _strip_checkpoint_messages

        msg = UserMessage(
            id="user-1",
            content=[
                {"type": "text", "text": "What is on this screen?"},
                {
                    "type": "image",
                    "source": {
                        "type": "data",
                        "value": "base64-png",
                        "mimeType": "image/png",
                    },
                },
            ],
        )
        event = MessagesSnapshotEvent(type=EventType.MESSAGES_SNAPSHOT, messages=[msg])

        _strip_checkpoint_messages(event)

        content = event.model_dump(by_alias=True)["messages"][0]["content"]
        assert content == [
            {"type": "text", "text": "What is on this screen?"},
            {
                "type": "binary",
                "mimeType": "image/png",
                "id": None,
                "url": None,
                "data": "base64-png",
                "filename": None,
            },
        ]

    def test_messages_snapshot_converts_provider_media_blocks_to_binary(self):
        """Raw Gemini/Anthropic-style media blocks cannot reach the FE."""
        from ag_ui.core import EventType, MessagesSnapshotEvent
        from ag_ui.core.types import UserMessage

        from retrieval_agent.api.routes.copilot import _strip_checkpoint_messages

        msg = UserMessage(id="user-1", content=[{"type": "text", "text": "stub"}])
        # Simulate raw provider blocks after LangChain/checkpoint round-trip;
        # these shapes are invalid for the FE snapshot schema until normalized.
        msg.content = [
            {"type": "text", "text": "Compare these screenshots"},
            {"type": "media", "mime_type": "image/jpeg", "data": "gemini-jpeg"},
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/png",
                    "data": "anthropic-png",
                },
            },
            {"type": "cache_control", "cache_type": "ephemeral"},
        ]
        event = MessagesSnapshotEvent(type=EventType.MESSAGES_SNAPSHOT, messages=[msg])

        _strip_checkpoint_messages(event)

        content = event.model_dump(by_alias=True)["messages"][0]["content"]
        assert [part["type"] for part in content] == ["text", "binary", "binary"]
        assert content[1]["mimeType"] == "image/jpeg"
        assert content[1]["data"] == "gemini-jpeg"
        assert content[2]["mimeType"] == "image/png"
        assert content[2]["data"] == "anthropic-png"

    def test_messages_snapshot_converts_typed_image_input_content_to_binary(self):
        """The production Pydantic ImageInputContent path is normalized."""
        from ag_ui.core import (
            EventType,
            ImageInputContent,
            InputContentDataSource,
            MessagesSnapshotEvent,
            TextInputContent,
        )
        from ag_ui.core.types import UserMessage

        from retrieval_agent.api.routes.copilot import _strip_checkpoint_messages

        msg = UserMessage(
            id="user-1",
            content=[
                TextInputContent(text="What is on this screen?"),
                ImageInputContent(
                    source=InputContentDataSource(value="base64-png", mime_type="image/png")
                ),
            ],
        )
        event = MessagesSnapshotEvent(type=EventType.MESSAGES_SNAPSHOT, messages=[msg])

        _strip_checkpoint_messages(event)

        content = event.model_dump(by_alias=True)["messages"][0]["content"]
        assert [part["type"] for part in content] == ["text", "binary"]
        assert content[1]["mimeType"] == "image/png"
        assert content[1]["data"] == "base64-png"

    def test_state_snapshot_normalizes_user_dict_content(self):
        """STATE_SNAPSHOT user dict content gets the same normalization."""
        from ag_ui.core import EventType, StateSnapshotEvent

        from retrieval_agent.api.routes.copilot import _strip_checkpoint_messages

        event = StateSnapshotEvent(
            type=EventType.STATE_SNAPSHOT,
            snapshot={
                "messages": [
                    {
                        "id": "user-1",
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "see attached"},
                            {
                                "type": "image",
                                "source": {
                                    "type": "data",
                                    "value": "base64-png",
                                    "mimeType": "image/png",
                                },
                            },
                        ],
                    }
                ]
            },
        )

        _strip_checkpoint_messages(event)

        content = event.snapshot["messages"][0]["content"]
        assert [part.type for part in content] == ["text", "binary"]
        assert content[1].mime_type == "image/png"
        assert content[1].data == "base64-png"

    def test_messages_snapshot_converts_image_url_shapes_to_binary(self):
        """LangChain image_url dict and string forms are normalized."""
        from ag_ui.core import EventType, MessagesSnapshotEvent
        from ag_ui.core.types import UserMessage

        from retrieval_agent.api.routes.copilot import _strip_checkpoint_messages

        msg = UserMessage(id="user-1", content=[{"type": "text", "text": "stub"}])
        msg.content = [
            {"type": "text", "text": "see attached"},
            {
                "type": "image_url",
                "image_url": {"url": "data:image/png;base64,dict-b64"},
            },
            {
                "type": "image_url",
                "image_url": "data:image/jpeg;base64,string-b64",
            },
        ]
        event = MessagesSnapshotEvent(type=EventType.MESSAGES_SNAPSHOT, messages=[msg])

        _strip_checkpoint_messages(event)

        content = event.model_dump(by_alias=True)["messages"][0]["content"]
        assert [part["type"] for part in content] == ["text", "binary", "binary"]
        assert content[1]["mimeType"] == "image/png"
        assert content[1]["data"] == "dict-b64"
        assert content[2]["mimeType"] == "image/jpeg"
        assert content[2]["data"] == "string-b64"

    def test_state_snapshot_does_not_mutate_live_basemessage_content(self):
        """AI-643 regression: STATE_SNAPSHOT normalization must not flip the
        graph's live ``HumanMessage.content`` from LangChain ``image_url``
        blocks to AG-UI ``BinaryInputContent`` Pydantic objects.

        ``ag_ui_langgraph.LangGraphAgent.get_state_snapshot`` only filters
        keys; it never copies the messages list. When the first
        STATE_SNAPSHOT fires between graph entry and the
        ``conversational_gate`` / ``agent`` nodes, the snapshot's
        ``HumanMessage`` instances are the same objects the graph still
        holds in state. Mutating ``msg.content`` in place therefore
        corrupts state for every subsequent node — the LLM call inside
        ``agent_node`` then sees ``content=[BinaryInputContent(...)]``
        (which Anthropic-on-Vertex rejects, surfacing as the
        ``"An unexpected error occurred. Please try again."`` toast)
        and ormsgpack can't serialise the state for the checkpointer.
        """
        from ag_ui.core import EventType, StateSnapshotEvent
        from langchain_core.messages import HumanMessage

        from retrieval_agent.api.routes.copilot import _strip_checkpoint_messages

        live_msg = HumanMessage(
            id="msg-1",
            content=[
                {"type": "text", "text": "What is in this image?"},
                {
                    "type": "image_url",
                    "image_url": {"url": "data:image/jpeg;base64,base64-jpeg"},
                },
            ],
        )
        original_content_ref = live_msg.content

        event = StateSnapshotEvent(
            type=EventType.STATE_SNAPSHOT,
            snapshot={"messages": [live_msg]},
        )

        _strip_checkpoint_messages(event)

        assert live_msg.content is original_content_ref
        assert [part["type"] for part in live_msg.content] == ["text", "image_url"]
        assert live_msg.content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")

        snapshot_msg = event.snapshot["messages"][0]
        snapshot_content = snapshot_msg.content
        assert [part.type for part in snapshot_content] == ["text", "binary"]
        assert snapshot_content[1].mime_type == "image/jpeg"
        assert snapshot_content[1].data == "base64-jpeg"

    def test_state_snapshot_does_not_mutate_live_dict_message_content(self):
        """AI-643 regression: same protection as above when LangGraph
        delivers ``snapshot["messages"]`` as raw dicts (e.g. from a
        Postgres checkpoint replay) instead of typed BaseMessages.
        Sanitisation must clone the dict before rewriting ``content``.
        """
        from ag_ui.core import EventType, StateSnapshotEvent

        from retrieval_agent.api.routes.copilot import _strip_checkpoint_messages

        live_msg: dict[str, object] = {
            "id": "msg-1",
            "role": "user",
            "content": [
                {"type": "text", "text": "ping"},
                {
                    "type": "image_url",
                    "image_url": {"url": "data:image/png;base64,base64-png"},
                },
            ],
        }
        original_content_ref = live_msg["content"]

        event = StateSnapshotEvent(
            type=EventType.STATE_SNAPSHOT,
            snapshot={"messages": [live_msg]},
        )

        _strip_checkpoint_messages(event)

        assert live_msg["content"] is original_content_ref
        assert isinstance(live_msg["content"], list)
        assert [part["type"] for part in live_msg["content"]] == ["text", "image_url"]

        snapshot_content = event.snapshot["messages"][0]["content"]
        assert [part.type for part in snapshot_content] == ["text", "binary"]
        assert snapshot_content[1].mime_type == "image/png"
        assert snapshot_content[1].data == "base64-png"

    def test_state_snapshot_filters_internal_messages_without_mutating_originals(
        self,
    ):
        """Internal-message filtering must not mutate the original
        message list either — ``snapshot["messages"]`` should be a fresh
        list of clones, leaving the live state's list and individual
        BaseMessage instances untouched.
        """
        from ag_ui.core import EventType, StateSnapshotEvent
        from langchain_core.messages import HumanMessage

        from retrieval_agent.api.routes.copilot import _strip_checkpoint_messages

        keep_msg = HumanMessage(id="keep", content="hello")
        drop_msg = HumanMessage(id="ckpt", content="checkpoint", name=CHECKPOINT_MSG_NAME)
        live_messages = [keep_msg, drop_msg]

        event = StateSnapshotEvent(
            type=EventType.STATE_SNAPSHOT,
            snapshot={"messages": live_messages},
        )

        _strip_checkpoint_messages(event)

        assert live_messages == [keep_msg, drop_msg]
        assert [m.id for m in event.snapshot["messages"]] == ["keep"]
        assert event.snapshot["messages"][0] is not keep_msg


# =============================================================================
# TEST 5: Regression Prevention
# =============================================================================


class TestRegressionPrevention:
    """Tests to prevent the AttributeError regression."""

    @pytest.mark.asyncio
    async def test_raw_output_causes_no_crash(self):
        """Simulates the exact crash scenario and verifies it's handled."""
        from retrieval_agent.api.routes.copilot import ContextAwareLangGraphAgent

        agent = ContextAwareLangGraphAgent(name="test", graph=MagicMock())

        crash_event = {
            "event": "on_tool_end",
            "data": {
                "output": [
                    {"id": "doc1", "content": "...", "score": 0.95},
                    {"id": "doc2", "content": "...", "score": 0.87},
                ]
            },
        }

        results = []
        async for result in agent._handle_single_event(crash_event, {}):
            results.append(result)

        assert len(results) == 0

    @pytest.mark.asyncio
    async def test_toolmessage_output_still_works(self):
        """Proper ToolMessage outputs are still processed."""
        from retrieval_agent.api.routes.copilot import ContextAwareLangGraphAgent

        agent = ContextAwareLangGraphAgent(name="test", graph=MagicMock())

        proper_event = {
            "event": "on_tool_end",
            "data": {
                "output": ToolMessage(
                    content='[{"id": "doc1"}]',
                    tool_call_id="call_123",
                    name="tavily_search",
                )
            },
        }

        async def mock_parent(self, event, state):
            yield "processed_properly"

        with patch.object(
            agent.__class__.__bases__[0],
            "_handle_single_event",
            mock_parent,
        ):
            results = []
            async for result in agent._handle_single_event(proper_event, {}):
                results.append(result)

            assert len(results) == 1


# =============================================================================
# TEST 6: Graph Routing
# =============================================================================


class TestGraphRouting:
    """Validate graph routing logic for the ReAct pattern."""

    def test_route_entry_with_tools(self):
        """route_entry returns 'slash_dispatch' when tools are present.

        Spec 017 originally wired START → conversational_gate. The
        Thinky Actions integration inserts a slash_dispatch node in
        front of the gate (L7 of the LRA integration scope), so the
        first hop is now slash_dispatch for every tool-bearing turn.
        slash_dispatch passes through to conversational_gate on any
        non-slash message, preserving the prior behaviour for all
        Spec-017 flows.
        """
        from retrieval_agent.graph.retrieval_graph import route_entry

        state = {"tools": [{"name": "tavily_search"}]}
        assert route_entry(state) == "slash_dispatch"

    def test_route_entry_without_tools(self):
        """route_entry returns 'direct_response' when no tools."""
        from retrieval_agent.graph.retrieval_graph import route_entry

        state = {"tools": []}
        assert route_entry(state) == "direct_response"

    def test_route_entry_missing_tools(self):
        """route_entry returns 'direct_response' when tools key missing."""
        from retrieval_agent.graph.retrieval_graph import route_entry

        state = {}
        assert route_entry(state) == "direct_response"

    def test_should_continue_with_tool_calls(self):
        """should_continue returns 'tools' when last message has tool_calls."""
        from langchain_core.messages import AIMessage

        from retrieval_agent.graph.retrieval_graph import should_continue

        msg = AIMessage(
            content="",
            tool_calls=[{"id": "call_1", "name": "search", "args": {}}],
        )
        state = {"messages": [msg]}
        assert should_continue(state) == "tools"

    def test_should_continue_without_tool_calls(self):
        """should_continue routes to finalize when last message has no tool_calls (Spec 017)."""
        from langchain_core.messages import AIMessage

        from retrieval_agent.graph.retrieval_graph import should_continue

        msg = AIMessage(content="Here is the answer.")
        state = {"messages": [msg]}
        assert should_continue(state) == "finalize"

    def test_should_continue_empty_messages(self):
        """should_continue routes to finalize when messages empty (Spec 017)."""
        from retrieval_agent.graph.retrieval_graph import should_continue

        state = {"messages": []}
        assert should_continue(state) == "finalize"
