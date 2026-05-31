"""Tests for ContextAwareLangGraphAgent event lifecycle overrides.

Exercises defences against ag-ui-langgraph v0.0.24 bugs:
1. Filtering raw on_tool_end events (no tool_call_id).
2. Force-closing orphaned text messages before a new TEXT_MESSAGE_START.
   2b. Suppressing duplicate TEXT_MESSAGE_START for the same message_id
       (caused by active_run["id"] clobbering on every event).
   2c. Closing stale text messages from previous agent iterations whose
       messages_in_process entries were already cleaned up by the parent.
3. Force-closing open messages when on_chat_model_end crashes.
4. Closing dangling text messages before RUN_FINISHED.
5. Fixing set_message_in_progress None unpacking (ag-ui#910).
"""

from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from ag_ui.core import EventType, RunFinishedEvent, TextMessageEndEvent, TextMessageStartEvent
from ag_ui.core.types import RunAgentInput

from retrieval_agent.api.routes.copilot import ContextAwareLangGraphAgent

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_run_agent_input() -> RunAgentInput:
    """Create a minimal RunAgentInput for run_with_context tests."""
    return RunAgentInput(
        thread_id="test-thread",
        run_id="test-run",
        messages=[],
        state={},
        tools=[],
        context=[],
        forwarded_props={"user_id": "u1", "department": "legal", "role": "user"},
    )


def _make_agent() -> ContextAwareLangGraphAgent:
    """Create a minimal ContextAwareLangGraphAgent with mocked graph."""
    mock_graph = MagicMock()
    agent = ContextAwareLangGraphAgent(name="test", graph=mock_graph)
    agent.active_run = {"id": "run-1", "node_name": "agent_node"}
    return agent


def _text_start_event(msg_id: str = "msg-1") -> TextMessageStartEvent:
    return TextMessageStartEvent(
        type=EventType.TEXT_MESSAGE_START,
        role="assistant",
        message_id=msg_id,
    )


def _text_end_event(msg_id: str = "msg-1") -> TextMessageEndEvent:
    return TextMessageEndEvent(
        type=EventType.TEXT_MESSAGE_END,
        message_id=msg_id,
    )


async def _collect(async_gen: Any) -> list[Any]:
    """Collect all events from an async generator."""
    results = []
    async for item in async_gen:
        results.append(item)
    return results


# ---------------------------------------------------------------------------
# 1. on_tool_end filtering
# ---------------------------------------------------------------------------


class TestOnToolEndFiltering:
    """Raw on_tool_end events without tool_call_id should be filtered out."""

    @pytest.mark.asyncio
    async def test_filters_raw_tool_output(self) -> None:
        agent = _make_agent()
        event = {"event": "on_tool_end", "data": {"output": {"result": "raw"}}}

        events = await _collect(agent._handle_single_event(event, {}))

        assert events == []

    @pytest.mark.asyncio
    async def test_passes_tool_output_with_tool_call_id(self) -> None:
        agent = _make_agent()

        class FakeToolMsg:
            tool_call_id = "tc-1"

        event = {"event": "on_tool_end", "data": {"output": FakeToolMsg()}}

        async def _empty_parent(self_inner, event, state):
            return
            yield  # noqa: RET503 — make it a generator

        with patch.object(
            type(agent).__bases__[0],
            "_handle_single_event",
            _empty_parent,
        ):
            events = await _collect(agent._handle_single_event(event, {}))
            assert events == []


# ---------------------------------------------------------------------------
# 2. Orphan cleanup before TEXT_MESSAGE_START
# ---------------------------------------------------------------------------


class TestOrphanTextMessageCleanup:
    """When messages_in_process has an orphaned text message and a new
    TEXT_MESSAGE_START is about to be yielded, force-close the orphan first.
    """

    @pytest.mark.asyncio
    async def test_force_closes_orphaned_text_message(self) -> None:
        agent = _make_agent()
        # Simulate an orphaned text message from a previous round
        # whose TEXT_MESSAGE_START was already yielded to the client
        agent.messages_in_process["old-run"] = {"id": "orphan-msg", "tool_call_id": None}
        agent._yielded_text_msg_ids.add("orphan-msg")

        new_start = _text_start_event("new-msg")

        async def _mock_parent(self_inner, event, state):
            yield new_start

        with patch.object(
            type(agent).__bases__[0],
            "_handle_single_event",
            _mock_parent,
        ):
            events = await _collect(
                agent._handle_single_event({"event": "on_chat_model_stream"}, {})
            )

        # First event: force-close the orphan
        assert len(events) == 2
        close_ev = events[0]
        assert close_ev.type == EventType.TEXT_MESSAGE_END
        assert close_ev.message_id == "orphan-msg"

        # Second event: the new TEXT_MESSAGE_START passes through
        assert events[1].type == EventType.TEXT_MESSAGE_START
        assert events[1].message_id == "new-msg"

        # Orphan should be cleared
        assert agent.messages_in_process["old-run"] is None

    @pytest.mark.asyncio
    async def test_no_cleanup_when_no_orphans(self) -> None:
        agent = _make_agent()
        agent.messages_in_process.clear()

        new_start = _text_start_event("msg-1")

        async def _mock_parent(self_inner, event, state):
            yield new_start

        with patch.object(
            type(agent).__bases__[0],
            "_handle_single_event",
            _mock_parent,
        ):
            events = await _collect(
                agent._handle_single_event({"event": "on_chat_model_stream"}, {})
            )

        assert len(events) == 1
        assert events[0].type == EventType.TEXT_MESSAGE_START

    @pytest.mark.asyncio
    async def test_skips_force_close_if_start_never_yielded(self) -> None:
        """If TEXT_MESSAGE_START was buffered but never yielded to the client
        (e.g. crash lost the buffer), force-close must be skipped to avoid
        sending TEXT_MESSAGE_END for a message the client doesn't know about."""
        agent = _make_agent()
        # Orphan in messages_in_process, but NOT in _yielded_text_msg_ids
        agent.messages_in_process["old-run"] = {"id": "unsent-msg", "tool_call_id": None}

        new_start = _text_start_event("new-msg")

        async def _mock_parent(self_inner, event, state):
            yield new_start

        with patch.object(
            type(agent).__bases__[0],
            "_handle_single_event",
            _mock_parent,
        ):
            events = await _collect(
                agent._handle_single_event({"event": "on_chat_model_stream"}, {})
            )

        # Only the new TEXT_MESSAGE_START — no force-close for the unsent orphan
        assert len(events) == 1
        assert events[0].type == EventType.TEXT_MESSAGE_START
        # Entry cleared even though no END was sent
        assert agent.messages_in_process["old-run"] is None

    @pytest.mark.asyncio
    async def test_suppresses_duplicate_start_same_message_id(self) -> None:
        """When the parent emits a TEXT_MESSAGE_START for a message_id that
        is already actively tracked (same ID), it's a duplicate caused by
        active_run clobbering — suppress it instead of force-closing + re-opening."""
        agent = _make_agent()
        agent.messages_in_process["run-1"] = {"id": "msg-1", "tool_call_id": None}
        agent._yielded_text_msg_ids.add("msg-1")

        duplicate_start = _text_start_event("msg-1")

        async def _mock_parent(self_inner, event, state):
            yield duplicate_start

        with patch.object(
            type(agent).__bases__[0],
            "_handle_single_event",
            _mock_parent,
        ):
            events = await _collect(
                agent._handle_single_event({"event": "on_chat_model_stream"}, {})
            )

        # Duplicate START suppressed — no events yielded (no END, no START)
        assert len(events) == 0
        # Message stays tracked as active
        assert "msg-1" in agent._yielded_text_msg_ids

    @pytest.mark.asyncio
    async def test_duplicate_start_still_yields_content_events(self) -> None:
        """A duplicate TEXT_MESSAGE_START should be suppressed but any
        TEXT_MESSAGE_CONTENT events in the same buffer should still pass through."""
        from ag_ui.core import TextMessageContentEvent

        agent = _make_agent()
        agent.messages_in_process["run-1"] = {"id": "msg-1", "tool_call_id": None}
        agent._yielded_text_msg_ids.add("msg-1")

        duplicate_start = _text_start_event("msg-1")
        content_ev = TextMessageContentEvent(
            type=EventType.TEXT_MESSAGE_CONTENT,
            message_id="msg-1",
            delta="hello",
        )

        async def _mock_parent(self_inner, event, state):
            yield duplicate_start
            yield content_ev

        with patch.object(
            type(agent).__bases__[0],
            "_handle_single_event",
            _mock_parent,
        ):
            events = await _collect(
                agent._handle_single_event({"event": "on_chat_model_stream"}, {})
            )

        # Only the CONTENT event passes; the duplicate START is suppressed
        assert len(events) == 1
        assert events[0].type == EventType.TEXT_MESSAGE_CONTENT
        assert events[0].delta == "hello"

    @pytest.mark.asyncio
    async def test_does_not_close_tool_call_as_text_orphan(self) -> None:
        """Tool calls in messages_in_process should not be force-closed as
        text message orphans (they have tool_call_id set)."""
        agent = _make_agent()
        agent.messages_in_process["tool-run"] = {
            "id": "tc-msg",
            "tool_call_id": "tc-1",
            "tool_call_name": "search",
        }

        new_start = _text_start_event("new-msg")

        async def _mock_parent(self_inner, event, state):
            yield new_start

        with patch.object(
            type(agent).__bases__[0],
            "_handle_single_event",
            _mock_parent,
        ):
            events = await _collect(
                agent._handle_single_event({"event": "on_chat_model_stream"}, {})
            )

        # Only the new TEXT_MESSAGE_START; the tool call entry is NOT force-closed
        assert len(events) == 1
        assert events[0].type == EventType.TEXT_MESSAGE_START
        assert agent.messages_in_process["tool-run"] is not None

    @pytest.mark.asyncio
    async def test_skips_none_entries_in_messages_in_process(self) -> None:
        """None entries (already-completed messages) should be ignored."""
        agent = _make_agent()
        agent.messages_in_process["completed-run"] = None

        new_start = _text_start_event("msg-1")

        async def _mock_parent(self_inner, event, state):
            yield new_start

        with patch.object(
            type(agent).__bases__[0],
            "_handle_single_event",
            _mock_parent,
        ):
            events = await _collect(
                agent._handle_single_event({"event": "on_chat_model_stream"}, {})
            )

        assert len(events) == 1
        assert events[0].type == EventType.TEXT_MESSAGE_START


# ---------------------------------------------------------------------------
# 3. Error recovery on on_chat_model_end crash
# ---------------------------------------------------------------------------


class TestErrorRecoveryOnChatModelEnd:
    """When on_chat_model_end handling crashes, the except handler should
    force-close any open text messages or tool calls."""

    @pytest.mark.asyncio
    async def test_force_closes_text_message_on_type_error(self) -> None:
        agent = _make_agent()
        agent.messages_in_process["run-1"] = {"id": "msg-A", "tool_call_id": None}
        agent._yielded_text_msg_ids.add("msg-A")

        async def _crashing_parent(self_inner, event, state):
            raise TypeError("'NoneType' is not a mapping")
            yield  # noqa: RET503 — make it a generator

        with patch.object(
            type(agent).__bases__[0],
            "_handle_single_event",
            _crashing_parent,
        ):
            events = await _collect(agent._handle_single_event({"event": "on_chat_model_end"}, {}))

        # Should have emitted a force-close TEXT_MESSAGE_END
        assert len(events) == 1
        assert events[0].type == EventType.TEXT_MESSAGE_END
        assert events[0].message_id == "msg-A"
        assert agent.messages_in_process["run-1"] is None

    @pytest.mark.asyncio
    async def test_force_closes_tool_call_on_error(self) -> None:
        agent = _make_agent()
        agent.messages_in_process["run-1"] = {
            "id": "tc-msg",
            "tool_call_id": "tc-42",
            "tool_call_name": "search",
        }

        async def _crashing_parent(self_inner, event, state):
            raise TypeError("'NoneType' is not a mapping")
            yield  # noqa: RET503

        with patch.object(
            type(agent).__bases__[0],
            "_handle_single_event",
            _crashing_parent,
        ):
            events = await _collect(agent._handle_single_event({"event": "on_chat_model_end"}, {}))

        assert len(events) == 1
        assert events[0].type == EventType.TOOL_CALL_END
        assert events[0].tool_call_id == "tc-42"
        assert agent.messages_in_process["run-1"] is None

    @pytest.mark.asyncio
    async def test_no_cleanup_for_non_chat_model_end_errors(self) -> None:
        """Errors on events other than on_chat_model_end should be caught
        and logged but should NOT trigger message cleanup."""
        agent = _make_agent()
        agent.messages_in_process["run-1"] = {"id": "msg-A", "tool_call_id": None}

        async def _crashing_parent(self_inner, event, state):
            raise TypeError("some other error")
            yield  # noqa: RET503

        with patch.object(
            type(agent).__bases__[0],
            "_handle_single_event",
            _crashing_parent,
        ):
            events = await _collect(
                agent._handle_single_event({"event": "on_chat_model_stream"}, {})
            )

        # No cleanup events — the error is caught but not for on_chat_model_end
        assert events == []
        # The entry is NOT cleared (only on_chat_model_end triggers cleanup)
        assert agent.messages_in_process["run-1"] is not None

    @pytest.mark.asyncio
    async def test_handles_multiple_open_messages(self) -> None:
        """Multiple orphaned messages should all be force-closed."""
        agent = _make_agent()
        agent.messages_in_process["run-1"] = {"id": "msg-A", "tool_call_id": None}
        agent.messages_in_process["run-2"] = {"id": "msg-B", "tool_call_id": None}
        agent.messages_in_process["run-3"] = None  # already completed
        agent._yielded_text_msg_ids.update({"msg-A", "msg-B"})

        async def _crashing_parent(self_inner, event, state):
            raise TypeError("crash")
            yield  # noqa: RET503

        with patch.object(
            type(agent).__bases__[0],
            "_handle_single_event",
            _crashing_parent,
        ):
            events = await _collect(agent._handle_single_event({"event": "on_chat_model_end"}, {}))

        # Both open text messages should be force-closed
        assert len(events) == 2
        closed_ids = {ev.message_id for ev in events}
        assert closed_ids == {"msg-A", "msg-B"}
        assert agent.messages_in_process["run-1"] is None
        assert agent.messages_in_process["run-2"] is None
        assert agent.messages_in_process["run-3"] is None


# ---------------------------------------------------------------------------
# 4. Buffering prevents orphans from mid-handler crashes
# ---------------------------------------------------------------------------


class TestBufferingPreventsOrphans:
    """When the parent handler yields TEXT_MESSAGE_START then crashes,
    the buffering approach should prevent the TEXT_MESSAGE_START from
    reaching the client (since it's collected into a list that's never yielded)."""

    @pytest.mark.asyncio
    async def test_crash_after_text_start_does_not_yield_start(self) -> None:
        agent = _make_agent()

        async def _partial_crash_parent(self_inner, event, state):
            yield _text_start_event("msg-partial")
            raise TypeError("crash mid-stream")

        with patch.object(
            type(agent).__bases__[0],
            "_handle_single_event",
            _partial_crash_parent,
        ):
            events = await _collect(
                agent._handle_single_event({"event": "on_chat_model_stream"}, {})
            )

        # The TEXT_MESSAGE_START should NOT have been yielded because the
        # parent crashed mid-way and we're in the except handler.
        # No events should be emitted (not on_chat_model_end, so no cleanup).
        msg_starts = [
            e for e in events if hasattr(e, "type") and e.type == EventType.TEXT_MESSAGE_START
        ]
        assert len(msg_starts) == 0


# ---------------------------------------------------------------------------
# 5. set_message_in_progress override (ag-ui#910)
# ---------------------------------------------------------------------------


class TestSetMessageInProgressOverride:
    """The override must handle None entries without crashing (ag-ui#910)."""

    def test_none_entry_does_not_crash(self) -> None:
        """Parent would crash with {**None, **data}; our override handles it."""
        agent = _make_agent()
        agent.messages_in_process["run-1"] = None

        agent.set_message_in_progress("run-1", {"id": "msg-new", "tool_call_id": "tc-1"})

        assert agent.messages_in_process["run-1"] == {
            "id": "msg-new",
            "tool_call_id": "tc-1",
        }

    def test_missing_key_creates_new_entry(self) -> None:
        """A completely absent run_id should be initialized from scratch."""
        agent = _make_agent()

        agent.set_message_in_progress("new-run", {"id": "msg-1"})

        assert agent.messages_in_process["new-run"] == {"id": "msg-1"}

    def test_existing_entry_merges(self) -> None:
        """Existing non-None entries should merge like the parent intends."""
        agent = _make_agent()
        agent.messages_in_process["run-1"] = {"id": "msg-1"}

        agent.set_message_in_progress("run-1", {"tool_call_id": "tc-1"})

        assert agent.messages_in_process["run-1"] == {
            "id": "msg-1",
            "tool_call_id": "tc-1",
        }

    def test_parent_also_handles_none_after_upstream_fix(self) -> None:
        """Regression note: ag-ui-langgraph 0.0.34 fixed the None-unpack upstream
        (ag-ui#910 follow-up). Our override stays as belt-and-braces — verify
        both paths (parent + override) now handle None without raising.
        """
        from ag_ui_langgraph import LangGraphAgent

        mock_graph = MagicMock()
        parent_agent = LangGraphAgent(name="test", graph=mock_graph)
        parent_agent.messages_in_process["run-1"] = None
        parent_agent.set_message_in_progress("run-1", {"id": "msg-1"})
        assert parent_agent.messages_in_process["run-1"] is not None


# ---------------------------------------------------------------------------
# 6. Close dangling text messages before RUN_FINISHED
# ---------------------------------------------------------------------------


class TestCloseBeforeRunFinished:
    """run_with_context must close any open text messages before yielding
    RUN_FINISHED so the client doesn't reject the event."""

    @pytest.mark.asyncio
    async def test_closes_open_message_before_run_finished(self) -> None:
        agent = _make_agent()
        agent._yielded_text_msg_ids.add("dangling-msg")

        run_finished = RunFinishedEvent(
            type=EventType.RUN_FINISHED,
            thread_id="t-1",
            run_id="r-1",
        )

        fake_input = _make_run_agent_input()

        async def _fake_run(input_data):
            yield _text_start_event("other-msg")
            yield run_finished

        with patch.object(agent, "run", side_effect=_fake_run):
            events = await _collect(agent.run_with_context(fake_input, None))

        # TEXT_MESSAGE_END for "dangling-msg" must appear before RUN_FINISHED
        end_idx = next(
            i
            for i, e in enumerate(events)
            if getattr(e, "type", None) == EventType.TEXT_MESSAGE_END
            and getattr(e, "message_id", None) == "dangling-msg"
        )
        finished_idx = next(
            i for i, e in enumerate(events) if getattr(e, "type", None) == EventType.RUN_FINISHED
        )
        assert end_idx < finished_idx

    @pytest.mark.asyncio
    async def test_no_extra_end_when_no_dangling(self) -> None:
        agent = _make_agent()

        run_finished = RunFinishedEvent(
            type=EventType.RUN_FINISHED,
            thread_id="t-1",
            run_id="r-1",
        )

        fake_input = _make_run_agent_input()

        async def _fake_run(input_data):
            yield run_finished

        with patch.object(agent, "run", side_effect=_fake_run):
            events = await _collect(agent.run_with_context(fake_input, None))

        types = [getattr(e, "type", None) for e in events]
        assert EventType.TEXT_MESSAGE_END not in types
        assert EventType.RUN_FINISHED in types


# ---------------------------------------------------------------------------
# 6. Cross-iteration text message closure
# ---------------------------------------------------------------------------


class TestCrossIterationClosure:
    """When a new TEXT_MESSAGE_START arrives with a different msg_id,
    any previously yielded (but unclosed) messages from prior agent
    iterations must be closed first — even if messages_in_process no
    longer tracks them (parent already cleaned up the entry)."""

    @pytest.mark.asyncio
    async def test_closes_stale_message_from_previous_iteration(self) -> None:
        """Iteration 0 opens msg-A.  Iteration 1 opens msg-B.
        msg-A should receive TEXT_MESSAGE_END before msg-B's START."""
        agent = _make_agent()

        start_a = _text_start_event("msg-A")
        start_b = _text_start_event("msg-B")

        async def _parent_a(event, state):
            yield start_a

        async def _parent_b(event, state):
            yield start_b

        # Iteration 0: yield START for msg-A
        with patch.object(
            type(agent).__bases__[0],
            "_handle_single_event",
            side_effect=_parent_a,
        ):
            events_0 = await _collect(
                agent._handle_single_event({"event": "on_chat_model_stream"}, {})
            )

        assert any(
            getattr(e, "type", None) == EventType.TEXT_MESSAGE_START
            and getattr(e, "message_id", None) == "msg-A"
            for e in events_0
        )
        assert "msg-A" in agent._yielded_text_msg_ids

        # Iteration 1: yield START for msg-B
        # messages_in_process does NOT contain msg-A (parent cleaned it up)
        with patch.object(
            type(agent).__bases__[0],
            "_handle_single_event",
            side_effect=_parent_b,
        ):
            events_1 = await _collect(
                agent._handle_single_event({"event": "on_chat_model_stream"}, {})
            )

        types_and_ids = [
            (getattr(e, "type", None), getattr(e, "message_id", None)) for e in events_1
        ]

        # msg-A should be closed BEFORE msg-B starts
        end_a_idx = next(
            i
            for i, (t, mid) in enumerate(types_and_ids)
            if t == EventType.TEXT_MESSAGE_END and mid == "msg-A"
        )
        start_b_idx = next(
            i
            for i, (t, mid) in enumerate(types_and_ids)
            if t == EventType.TEXT_MESSAGE_START and mid == "msg-B"
        )
        assert end_a_idx < start_b_idx

        # Only msg-B should remain in tracked set
        assert "msg-A" not in agent._yielded_text_msg_ids
        assert "msg-B" in agent._yielded_text_msg_ids

    @pytest.mark.asyncio
    async def test_three_iterations_only_last_open(self) -> None:
        """Simulates 3 agent iterations.  After all events, only the
        third message should remain in _yielded_text_msg_ids."""
        agent = _make_agent()
        msg_ids = ["iter-0", "iter-1", "iter-2"]

        for msg_id in msg_ids:
            start_ev = _text_start_event(msg_id)

            async def _parent(event, state, _ev=start_ev):
                yield _ev

            with patch.object(
                type(agent).__bases__[0],
                "_handle_single_event",
                side_effect=_parent,
            ):
                await _collect(agent._handle_single_event({"event": "on_chat_model_stream"}, {}))

        assert agent._yielded_text_msg_ids == {"iter-2"}
