"""Regression tests for AI-635: late RUN_ERROR after successful response.

The bug: a multimodal first turn followed by a follow-up surfaced
``"An error occurred processing your request."`` toast in the UI even
though the assistant's answer had already streamed and rendered.  Root
cause was a downstream ``ValueError`` (typically a Pydantic snapshot
serialization error or AG-UI lifecycle cleanup glitch) being caught by
the generic ``except ValueError`` branch in the copilot stream
generator and converted into a ``RUN_ERROR`` event after content was
already on screen.

The fix tracks whether content has been delivered (TEXT_MESSAGE_END /
MESSAGES_SNAPSHOT / RUN_FINISHED yielded) and, on a post-content
exception, downgrades the user-facing ``RUN_ERROR`` to a structured-log
warning.  Pre-content failures still emit the appropriate user-facing
error event.

These tests exercise the extracted ``_stream_copilot_events`` helper
directly so we can drive deterministic agent event sequences without
spinning up a FastAPI app or a real graph.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, AsyncIterator, Sequence
from typing import Any

import pytest
from ag_ui.core import (
    EventType,
    MessagesSnapshotEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateSnapshotEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
)
from ag_ui.core.types import RunAgentInput, UserMessage
from ag_ui.encoder import EventEncoder

from retrieval_agent.api.routes.copilot import (
    _CONTENT_DELIVERED_EVENT_TYPES,
    StreamOutcome,
    ValidatedUserProps,
    _stream_copilot_events,
)


def _decode_sse_events(chunks: Sequence[str]) -> list[dict[str, Any]]:
    """Decode a list of SSE chunks back into AG-UI event dicts."""
    events: list[dict[str, Any]] = []
    for chunk in chunks:
        for line in chunk.splitlines():
            if line.startswith("data: "):
                events.append(json.loads(line[len("data: ") :]))
    return events


def _make_input(thread_id: str = "t-635") -> RunAgentInput:
    """Minimal RunAgentInput stub — only fields the helper actually reads."""
    return RunAgentInput(
        thread_id=thread_id,
        run_id="r-1",
        messages=[],
        tools=[],
        context=[],
        state={},
        forwarded_props={},
    )


def _make_props() -> ValidatedUserProps:
    return ValidatedUserProps()


def _text_message_events(message_id: str = "m-1") -> list[Any]:
    """Realistic assistant text-message event triplet."""
    return [
        TextMessageStartEvent(
            type=EventType.TEXT_MESSAGE_START,
            message_id=message_id,
            role="assistant",
        ),
        TextMessageContentEvent(
            type=EventType.TEXT_MESSAGE_CONTENT,
            message_id=message_id,
            delta="Here is the answer.",
        ),
        TextMessageEndEvent(
            type=EventType.TEXT_MESSAGE_END,
            message_id=message_id,
        ),
    ]


def _multimodal_user_message(message_id: str = "u-1") -> UserMessage:
    """User message shape that previously triggered the bug — text + image."""
    return UserMessage(
        id=message_id,
        content=[
            {"type": "text", "text": "Compare these screenshots"},
            {
                "type": "image",
                "source": {
                    "type": "data",
                    "value": "iVBORw0KGgo=",
                    "mimeType": "image/png",
                },
            },
        ],
    )


class _FakeAgent:
    """Stand-in for ``ContextAwareLangGraphAgent`` driving a fixed event stream.

    The ``run_with_context`` async generator yields each provided event
    in order; if ``raise_after`` is set, raises that exception after the
    last event has been yielded — mirroring a post-content failure (e.g.
    snapshot serialization or AG-UI cleanup) that the AI-635 fix must
    suppress when content was already delivered.
    """

    def __init__(
        self,
        events: Sequence[Any],
        *,
        raise_after: BaseException | None = None,
        raise_at_index: int | None = None,
    ) -> None:
        self._events = list(events)
        self._raise_after = raise_after
        self._raise_at_index = raise_at_index

    async def run_with_context(
        self,
        input_data: RunAgentInput,
        validated_props: ValidatedUserProps,
    ) -> AsyncIterator[Any]:
        for idx, event in enumerate(self._events):
            if self._raise_at_index is not None and idx == self._raise_at_index:
                assert self._raise_after is not None
                raise self._raise_after
            yield event
        if self._raise_after is not None and self._raise_at_index is None:
            raise self._raise_after


async def _drain(gen: AsyncGenerator[str]) -> list[str]:
    chunks: list[str] = []
    async for chunk in gen:
        chunks.append(chunk)
    return chunks


@pytest.fixture
def encoder() -> EventEncoder:
    return EventEncoder(accept="text/event-stream")


@pytest.fixture(autouse=True)
def _patch_flush(monkeypatch):
    """Avoid touching real Phoenix tracer in unit tests."""
    import retrieval_agent.observability as obs

    monkeypatch.setattr(obs, "flush", lambda: None)
    return


# =============================================================================
# Sanity check — module-level constant is correct
# =============================================================================


class TestContentDeliveredEventTypes:
    """The fix's correctness hinges on this set being exactly the events
    after which a user has actionable content rendered."""

    def test_text_message_end_is_a_content_delivered_marker(self):
        assert EventType.TEXT_MESSAGE_END in _CONTENT_DELIVERED_EVENT_TYPES

    def test_messages_snapshot_is_a_content_delivered_marker(self):
        assert EventType.MESSAGES_SNAPSHOT in _CONTENT_DELIVERED_EVENT_TYPES

    def test_run_finished_is_a_content_delivered_marker(self):
        assert EventType.RUN_FINISHED in _CONTENT_DELIVERED_EVENT_TYPES

    def test_run_started_does_not_count(self):
        """RUN_STARTED fires before the LLM has produced anything; an
        error after RUN_STARTED but before any text MUST still surface
        as a user-facing RUN_ERROR (pre-content failure)."""
        assert EventType.RUN_STARTED not in _CONTENT_DELIVERED_EVENT_TYPES

    def test_text_message_start_does_not_count(self):
        """TEXT_MESSAGE_START on its own does not mean the user saw
        text — they need at least one CONTENT/END to read anything."""
        assert EventType.TEXT_MESSAGE_START not in _CONTENT_DELIVERED_EVENT_TYPES


# =============================================================================
# Happy path — clean stream, no errors, no RUN_ERROR
# =============================================================================


class TestHappyPath:
    """A clean stream must produce no RUN_ERROR and mark stream_ok=True."""

    @pytest.mark.asyncio
    async def test_clean_stream_marks_stream_ok_and_emits_no_error(self, encoder):
        events = [
            RunStartedEvent(type=EventType.RUN_STARTED, thread_id="t-635", run_id="r-1"),
            *_text_message_events(),
            MessagesSnapshotEvent(type=EventType.MESSAGES_SNAPSHOT, messages=[]),
            RunFinishedEvent(type=EventType.RUN_FINISHED, thread_id="t-635", run_id="r-1"),
        ]
        agent = _FakeAgent(events)
        outcome = StreamOutcome()

        chunks = await _drain(
            _stream_copilot_events(agent, _make_input(), _make_props(), encoder, outcome=outcome)
        )

        decoded = _decode_sse_events(chunks)
        assert [e["type"] for e in decoded] == [
            "RUN_STARTED",
            "TEXT_MESSAGE_START",
            "TEXT_MESSAGE_CONTENT",
            "TEXT_MESSAGE_END",
            "MESSAGES_SNAPSHOT",
            "RUN_FINISHED",
        ]
        assert all(e["type"] != "RUN_ERROR" for e in decoded)
        assert outcome.stream_ok is True
        assert outcome.content_delivered is True


# =============================================================================
# AI-635 core regression — post-content errors must NOT surface RUN_ERROR
# =============================================================================


class TestPostContentValueErrorSuppression:
    """The exact AI-635 scenario: late ValueError after content rendered.

    These tests fail on the pre-fix code: that code unconditionally
    converted any ``ValueError`` to a generic
    ``"An error occurred processing your request."`` ``RUN_ERROR``,
    even when TEXT_MESSAGE_END / MESSAGES_SNAPSHOT / RUN_FINISHED had
    already been delivered to the client.
    """

    @pytest.mark.asyncio
    async def test_value_error_after_text_message_end_is_suppressed(self, encoder):
        events = [
            RunStartedEvent(type=EventType.RUN_STARTED, thread_id="t-635", run_id="r-1"),
            *_text_message_events(),
        ]
        # Late ValueError fires AFTER TEXT_MESSAGE_END — e.g. AG-UI
        # cleanup glitch or downstream Pydantic snapshot serialization
        # error against the M-4 multimodal HumanMessage in checkpoint.
        agent = _FakeAgent(
            events,
            raise_after=ValueError("PydanticSerializationError: invalid input for InputContent"),
        )
        outcome = StreamOutcome()

        chunks = await _drain(
            _stream_copilot_events(agent, _make_input(), _make_props(), encoder, outcome=outcome)
        )

        decoded = _decode_sse_events(chunks)
        # The TEXT_MESSAGE_END the user saw must still be present.
        assert any(e["type"] == "TEXT_MESSAGE_END" for e in decoded)
        # No generic VALUE_ERROR run-error after content.
        assert not any(e["type"] == "RUN_ERROR" for e in decoded), (
            f"Late RUN_ERROR poisoned a successful stream: {decoded}"
        )
        # Side-effect tasks should still run because the user got their answer.
        assert outcome.stream_ok is True
        assert outcome.content_delivered is True

    @pytest.mark.asyncio
    async def test_value_error_after_messages_snapshot_is_suppressed(self, encoder):
        events = [
            RunStartedEvent(type=EventType.RUN_STARTED, thread_id="t-635", run_id="r-1"),
            *_text_message_events(),
            MessagesSnapshotEvent(
                type=EventType.MESSAGES_SNAPSHOT,
                messages=[_multimodal_user_message()],
            ),
        ]
        # Snapshot was emitted; subsequent encoding hop fails.
        agent = _FakeAgent(events, raise_after=ValueError("post-snapshot serializer error"))
        outcome = StreamOutcome()

        chunks = await _drain(
            _stream_copilot_events(agent, _make_input(), _make_props(), encoder, outcome=outcome)
        )

        decoded = _decode_sse_events(chunks)
        assert any(e["type"] == "MESSAGES_SNAPSHOT" for e in decoded)
        assert not any(e["type"] == "RUN_ERROR" for e in decoded)
        assert outcome.stream_ok is True

    @pytest.mark.asyncio
    async def test_value_error_after_run_finished_is_suppressed(self, encoder):
        events = [
            RunStartedEvent(type=EventType.RUN_STARTED, thread_id="t-635", run_id="r-1"),
            *_text_message_events(),
            RunFinishedEvent(type=EventType.RUN_FINISHED, thread_id="t-635", run_id="r-1"),
        ]
        # Phoenix flush or post-stream hook raises after the run is finished.
        agent = _FakeAgent(events, raise_after=ValueError("late cleanup error"))
        outcome = StreamOutcome()

        chunks = await _drain(
            _stream_copilot_events(agent, _make_input(), _make_props(), encoder, outcome=outcome)
        )

        decoded = _decode_sse_events(chunks)
        assert decoded[-1]["type"] == "RUN_FINISHED"
        assert not any(e["type"] == "RUN_ERROR" for e in decoded)
        assert outcome.stream_ok is True

    @pytest.mark.asyncio
    async def test_pydantic_serialization_error_subclass_is_suppressed(self, encoder):
        """``PydanticSerializationError`` is a ``ValueError`` subclass —
        the most likely concrete cause of the AI-635 production failure."""
        from pydantic_core import PydanticSerializationError

        events = [
            RunStartedEvent(type=EventType.RUN_STARTED, thread_id="t-635", run_id="r-1"),
            *_text_message_events(),
            MessagesSnapshotEvent(type=EventType.MESSAGES_SNAPSHOT, messages=[]),
        ]
        agent = _FakeAgent(
            events,
            raise_after=PydanticSerializationError(
                "Expected `BinaryInputContent` - serialized value may not be as expected"
            ),
        )
        outcome = StreamOutcome()

        chunks = await _drain(
            _stream_copilot_events(agent, _make_input(), _make_props(), encoder, outcome=outcome)
        )

        decoded = _decode_sse_events(chunks)
        assert not any(e["type"] == "RUN_ERROR" for e in decoded)
        assert outcome.stream_ok is True


class TestPostContentOtherErrorSuppression:
    """Symmetric coverage: late ConnectionError / TimeoutError / generic
    Exception after content delivered must not poison the stream either."""

    @pytest.mark.asyncio
    async def test_connection_error_after_content_is_suppressed(self, encoder):
        events = [
            RunStartedEvent(type=EventType.RUN_STARTED, thread_id="t-635", run_id="r-1"),
            *_text_message_events(),
        ]
        agent = _FakeAgent(events, raise_after=ConnectionError("late KB hiccup"))
        outcome = StreamOutcome()

        chunks = await _drain(
            _stream_copilot_events(agent, _make_input(), _make_props(), encoder, outcome=outcome)
        )

        decoded = _decode_sse_events(chunks)
        assert not any(e["type"] == "RUN_ERROR" for e in decoded)
        assert outcome.stream_ok is True

    @pytest.mark.asyncio
    async def test_timeout_error_after_content_is_suppressed(self, encoder):
        events = [
            RunStartedEvent(type=EventType.RUN_STARTED, thread_id="t-635", run_id="r-1"),
            *_text_message_events(),
        ]
        agent = _FakeAgent(events, raise_after=TimeoutError("late timeout"))
        outcome = StreamOutcome()

        chunks = await _drain(
            _stream_copilot_events(agent, _make_input(), _make_props(), encoder, outcome=outcome)
        )

        decoded = _decode_sse_events(chunks)
        assert not any(e["type"] == "RUN_ERROR" for e in decoded)
        assert outcome.stream_ok is True

    @pytest.mark.asyncio
    async def test_unexpected_exception_after_content_is_suppressed(self, encoder):
        events = [
            RunStartedEvent(type=EventType.RUN_STARTED, thread_id="t-635", run_id="r-1"),
            *_text_message_events(),
        ]
        agent = _FakeAgent(events, raise_after=RuntimeError("unexpected bug"))
        outcome = StreamOutcome()

        chunks = await _drain(
            _stream_copilot_events(agent, _make_input(), _make_props(), encoder, outcome=outcome)
        )

        decoded = _decode_sse_events(chunks)
        assert not any(e["type"] == "RUN_ERROR" for e in decoded)
        assert outcome.stream_ok is True


# =============================================================================
# Pre-content errors must STILL emit user-facing RUN_ERROR
# (anti-regression: don't silently swallow real failures)
# =============================================================================


class TestPreContentErrorsStillSurface:
    """Genuine pre-response failures remain user-visible — the brief is
    explicit that we MUST NOT silence ValueErrors globally."""

    @pytest.mark.asyncio
    async def test_value_error_before_any_content_emits_generic_run_error(self, encoder):
        # Only RUN_STARTED yielded before the failure.
        events = [
            RunStartedEvent(type=EventType.RUN_STARTED, thread_id="t-635", run_id="r-1"),
        ]
        agent = _FakeAgent(events, raise_after=ValueError("graph compilation failed"))
        outcome = StreamOutcome()

        chunks = await _drain(
            _stream_copilot_events(agent, _make_input(), _make_props(), encoder, outcome=outcome)
        )

        decoded = _decode_sse_events(chunks)
        run_errors = [e for e in decoded if e["type"] == "RUN_ERROR"]
        assert len(run_errors) == 1
        assert run_errors[0]["code"] == "VALUE_ERROR"
        assert run_errors[0]["message"] == "An error occurred processing your request."
        assert outcome.stream_ok is False
        assert outcome.content_delivered is False

    @pytest.mark.asyncio
    async def test_message_id_not_found_keeps_friendly_history_toast(self, encoder):
        events: list[Any] = [
            RunStartedEvent(type=EventType.RUN_STARTED, thread_id="t-635", run_id="r-1"),
        ]
        agent = _FakeAgent(
            events,
            raise_after=ValueError(
                "Message ID not found in history (thread_id='t', snapshots_scanned=0)"
            ),
        )
        outcome = StreamOutcome()

        chunks = await _drain(
            _stream_copilot_events(agent, _make_input(), _make_props(), encoder, outcome=outcome)
        )

        decoded = _decode_sse_events(chunks)
        run_errors = [e for e in decoded if e["type"] == "RUN_ERROR"]
        assert len(run_errors) == 1
        assert run_errors[0]["code"] == "HISTORY_NOT_FOUND"

    @pytest.mark.asyncio
    async def test_connection_error_before_content_emits_connection_run_error(self, encoder):
        agent = _FakeAgent([], raise_after=ConnectionError("KB down"))
        outcome = StreamOutcome()

        chunks = await _drain(
            _stream_copilot_events(agent, _make_input(), _make_props(), encoder, outcome=outcome)
        )

        decoded = _decode_sse_events(chunks)
        run_errors = [e for e in decoded if e["type"] == "RUN_ERROR"]
        assert len(run_errors) == 1
        assert run_errors[0]["code"] == "CONNECTION_ERROR"

    @pytest.mark.asyncio
    async def test_timeout_error_before_content_emits_timeout_run_error(self, encoder):
        agent = _FakeAgent([], raise_after=TimeoutError("LLM timeout"))
        outcome = StreamOutcome()

        chunks = await _drain(
            _stream_copilot_events(agent, _make_input(), _make_props(), encoder, outcome=outcome)
        )

        decoded = _decode_sse_events(chunks)
        run_errors = [e for e in decoded if e["type"] == "RUN_ERROR"]
        assert len(run_errors) == 1
        assert run_errors[0]["code"] == "TIMEOUT_ERROR"

    @pytest.mark.asyncio
    async def test_unexpected_exception_before_content_emits_internal_run_error(self, encoder):
        agent = _FakeAgent([], raise_after=RuntimeError("oops"))
        outcome = StreamOutcome()

        chunks = await _drain(
            _stream_copilot_events(agent, _make_input(), _make_props(), encoder, outcome=outcome)
        )

        decoded = _decode_sse_events(chunks)
        run_errors = [e for e in decoded if e["type"] == "RUN_ERROR"]
        assert len(run_errors) == 1
        assert run_errors[0]["code"] == "INTERNAL_ERROR"


# =============================================================================
# Multimodal follow-up regression scenario (the actual ticket repro)
# =============================================================================


class TestMultimodalFollowUpScenario:
    """Replays the AI-635 ticket repro at the event-stream level.

    Turn 1 attaches screenshots and produces a tabular answer.  Turn 2
    references the prior screenshots ("do the same tables for these 3
    separately") and must not trip the late-error path.

    We can't replay the full graph in a unit test, but the symptom is
    architectural: a Pydantic snapshot serialization warning being
    raised as a ValueError after MESSAGES_SNAPSHOT / RUN_FINISHED.
    """

    @pytest.mark.asyncio
    async def test_multimodal_followup_with_late_serializer_error_renders_cleanly(self, encoder):
        from pydantic_core import PydanticSerializationError

        # Realistic event sequence for a follow-up turn that streams a
        # multi-table answer — text, then snapshots replaying the
        # multimodal user message + new assistant message, then
        # RUN_FINISHED, then the M-4 / multimodal-related serializer
        # blow-up that previously poisoned the stream.
        events = [
            RunStartedEvent(type=EventType.RUN_STARTED, thread_id="t-635", run_id="r-2"),
            *_text_message_events("ai-msg-2"),
            StateSnapshotEvent(
                type=EventType.STATE_SNAPSHOT,
                snapshot={"messages": [_multimodal_user_message()]},
            ),
            MessagesSnapshotEvent(
                type=EventType.MESSAGES_SNAPSHOT,
                messages=[_multimodal_user_message()],
            ),
            RunFinishedEvent(type=EventType.RUN_FINISHED, thread_id="t-635", run_id="r-2"),
        ]
        agent = _FakeAgent(
            events,
            raise_after=PydanticSerializationError(
                "Expected `BinaryInputContent` - serialized value may not be as expected"
            ),
        )
        outcome = StreamOutcome()

        chunks = await _drain(
            _stream_copilot_events(agent, _make_input(), _make_props(), encoder, outcome=outcome)
        )

        decoded = _decode_sse_events(chunks)
        types_seen = [e["type"] for e in decoded]

        # The visible answer events must all have reached the client.
        assert "TEXT_MESSAGE_END" in types_seen
        assert "MESSAGES_SNAPSHOT" in types_seen
        assert types_seen[-1] == "RUN_FINISHED"

        # The bug under test: NO generic late RUN_ERROR after the user
        # has seen their answer.
        assert "RUN_ERROR" not in types_seen, (
            f"AI-635 regression: late RUN_ERROR after rendered response (events: {types_seen})"
        )
        assert outcome.stream_ok is True


# =============================================================================
# StreamOutcome semantics
# =============================================================================


class TestStreamOutcome:
    """The outcome dataclass drives whether fire-and-forget tasks run."""

    def test_default_is_unready(self):
        o = StreamOutcome()
        assert o.stream_ok is False
        assert o.content_delivered is False

    @pytest.mark.asyncio
    async def test_stream_ok_set_after_clean_stream(self, encoder):
        agent = _FakeAgent(
            [RunFinishedEvent(type=EventType.RUN_FINISHED, thread_id="t", run_id="r")]
        )
        outcome = StreamOutcome()
        await _drain(
            _stream_copilot_events(agent, _make_input(), _make_props(), encoder, outcome=outcome)
        )
        assert outcome.stream_ok is True
        assert outcome.content_delivered is True

    @pytest.mark.asyncio
    async def test_stream_ok_remains_false_for_pre_content_failure(self, encoder):
        agent = _FakeAgent([], raise_after=ValueError("early failure"))
        outcome = StreamOutcome()
        await _drain(
            _stream_copilot_events(agent, _make_input(), _make_props(), encoder, outcome=outcome)
        )
        assert outcome.stream_ok is False
        assert outcome.content_delivered is False
