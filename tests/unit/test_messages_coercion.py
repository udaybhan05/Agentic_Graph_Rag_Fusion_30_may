"""Regression tests for ``coerce_message_text`` and list-form ``AIMessage`` content.

Spec 017 introduced an ``<agent_metadata>`` tag the agent appends to its
final answer.  Anthropic Claude with extended thinking returns
``AIMessage.content`` as a *list of content blocks* (e.g. a ``thinking``
block followed by a ``text`` block).  Earlier code paths used a naive
``isinstance(content, str)`` check which silently dropped the user-facing
text and made the metadata parser fall back to heuristics 100% of the
time in production.

These tests pin the canonical behaviour of:

- ``core.messages.coerce_message_text``
- ``graph.nodes.finalize.parse_agent_metadata``
- ``graph.nodes.finalize._extract_final_answer``
- ``api.routes.query._extract_answer_from_state``
"""

from __future__ import annotations

import importlib

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from retrieval_agent.core.messages import (
    coerce_message_text,
    flatten_ai_message_content,
    slice_current_turn_messages,
)
from retrieval_agent.graph.nodes.finalize import (
    _extract_final_answer,
    parse_agent_metadata,
)

# ---------------------------------------------------------------------------
# coerce_message_text
# ---------------------------------------------------------------------------


class TestCoerceMessageText:
    def test_returns_empty_for_none(self) -> None:
        assert coerce_message_text(None) == ""

    def test_returns_string_unchanged(self) -> None:
        assert coerce_message_text("hello world") == "hello world"

    def test_concatenates_text_blocks(self) -> None:
        content = [
            {"type": "text", "text": "Hello "},
            {"type": "text", "text": "world"},
        ]
        assert coerce_message_text(content) == "Hello world"

    def test_skips_thinking_blocks(self) -> None:
        content = [
            {"type": "thinking", "thinking": "Let me reason about this..."},
            {"type": "text", "text": "Final answer"},
        ]
        assert coerce_message_text(content) == "Final answer"

    def test_skips_tool_use_blocks(self) -> None:
        content = [
            {"type": "tool_use", "id": "abc", "name": "search", "input": {}},
            {"type": "text", "text": "Done"},
        ]
        assert coerce_message_text(content) == "Done"

    def test_handles_mixed_string_and_dict_blocks(self) -> None:
        content = ["raw string", {"type": "text", "text": "block"}]
        assert coerce_message_text(content) == "raw stringblock"

    def test_handles_blocks_without_type_as_text(self) -> None:
        # Some providers omit ``type`` and just provide ``text``.
        content = [{"text": "implicit text"}]
        assert coerce_message_text(content) == "implicit text"

    def test_returns_empty_for_empty_list(self) -> None:
        assert coerce_message_text([]) == ""

    def test_returns_empty_for_only_non_text_blocks(self) -> None:
        content = [
            {"type": "thinking", "thinking": "reasoning..."},
            {"type": "tool_use", "id": "x"},
        ]
        assert coerce_message_text(content) == ""

    def test_falls_back_to_str_for_unknown_shapes(self) -> None:
        # Defensive fallback — never raise on unexpected payloads.
        assert coerce_message_text(42) == "42"

    def test_extracts_text_from_agui_pydantic_blocks(self) -> None:
        # Regression: AG-UI multimodal turns deliver ``message.content`` as
        # a list of Pydantic ``TextInputContent`` / ``ImageInputContent`` /
        # ``DocumentInputContent`` instances, not LangChain dict blocks.
        # Without this branch, the helper fell through to ``str(content)``
        # and produced ``"[TextInputContent(type='text', text='...'), ...]"``,
        # which then failed downstream typed validation (``RAGSample.question``).
        from ag_ui.core import (
            ImageInputContent,
            InputContentUrlSource,
            TextInputContent,
        )

        content = [
            TextInputContent(text="Please review "),
            ImageInputContent(
                source=InputContentUrlSource(value="https://x/y.png", mime_type="image/png")
            ),
            TextInputContent(text="this CV."),
        ]
        assert coerce_message_text(content) == "Please review this CV."

    def test_returns_empty_for_only_image_pydantic_blocks(self) -> None:
        from ag_ui.core import ImageInputContent, InputContentUrlSource

        content = [
            ImageInputContent(
                source=InputContentUrlSource(value="https://x/y.png", mime_type="image/png")
            ),
        ]
        assert coerce_message_text(content) == ""


# ---------------------------------------------------------------------------
# slice_current_turn_messages — per-turn scoping used by judge / finalize
# ---------------------------------------------------------------------------


class TestSliceCurrentTurnMessages:
    def test_returns_full_list_when_no_human_message(self) -> None:
        msgs = [AIMessage(content="reply")]
        assert slice_current_turn_messages(msgs) == msgs

    def test_returns_empty_for_empty_input(self) -> None:
        assert slice_current_turn_messages([]) == []

    def test_slices_from_last_human_on_first_turn(self) -> None:
        msgs: list = [HumanMessage(content="q1"), AIMessage(content="a1")]
        assert slice_current_turn_messages(msgs) == msgs

    def test_excludes_prior_turn_history_on_followup(self) -> None:
        # Simulates a persisted thread where the user has already asked
        # one question, received an answer (with tool calls), and is now
        # asking a second question.  Without slicing, judge / finalize
        # would see the prior turn's ToolMessages and mis-score the new
        # answer.
        prior_turn = [
            HumanMessage(content="first question"),
            AIMessage(content="", tool_calls=[{"name": "t", "args": {}, "id": "1"}]),
            ToolMessage(content="prior result", name="t", tool_call_id="1"),
            AIMessage(content="first answer"),
        ]
        current_turn = [
            HumanMessage(content="second question"),
            AIMessage(content="", tool_calls=[{"name": "t", "args": {}, "id": "2"}]),
            ToolMessage(content="current result", name="t", tool_call_id="2"),
            AIMessage(content="second answer"),
        ]
        sliced = slice_current_turn_messages(prior_turn + current_turn)
        assert sliced == current_turn
        # The prior turn's ToolMessage must NOT leak into the slice.
        tool_contents = [m.content for m in sliced if isinstance(m, ToolMessage)]
        assert tool_contents == ["current result"]


# ---------------------------------------------------------------------------
# parse_agent_metadata with list-form content (the live P0 regression)
# ---------------------------------------------------------------------------


_METADATA_TAIL = (
    "<agent_metadata>"
    "<confidence>high</confidence>"
    "<grounding>fully_grounded</grounding>"
    "<reasoning>Cited from tool [1].</reasoning>"
    "</agent_metadata>"
)


class TestParseAgentMetadataListContent:
    def test_parses_metadata_from_list_content(self) -> None:
        """Pin the P0 fix: list-form content is the live Claude shape."""
        content = [
            {"type": "thinking", "thinking": "Let me think through this..."},
            {"type": "text", "text": f"The answer is 42.\n\n{_METADATA_TAIL}"},
        ]
        conf, grounding, reason = parse_agent_metadata(content)
        assert conf == "high"
        assert grounding == "fully_grounded"
        assert reason == "Cited from tool [1]."

    def test_parses_metadata_split_across_text_blocks(self) -> None:
        # The streaming pipeline can flush the agent_metadata tag across
        # multiple text blocks; the parser should still see it after
        # concatenation.
        content = [
            {"type": "text", "text": "The answer is 42.\n\n<agent_metadata>"},
            {"type": "text", "text": "<confidence>medium</confidence>"},
            {"type": "text", "text": "<grounding>partial</grounding>"},
            {"type": "text", "text": "<reasoning>r</reasoning></agent_metadata>"},
        ]
        conf, grounding, reason = parse_agent_metadata(content)
        assert conf == "medium"
        assert grounding == "partial"
        assert reason == "r"

    def test_returns_none_when_only_thinking_block(self) -> None:
        content = [
            {"type": "thinking", "thinking": "Just thoughts, no answer."},
        ]
        assert parse_agent_metadata(content) == (None, None, "")

    def test_handles_none_content_safely(self) -> None:
        assert parse_agent_metadata(None) == (None, None, "")


# ---------------------------------------------------------------------------
# _extract_final_answer with list-form content
# ---------------------------------------------------------------------------


class TestExtractFinalAnswerListContent:
    def test_extracts_text_from_list_content_aimessage(self) -> None:
        msgs = [
            HumanMessage(content="What is the answer?"),
            AIMessage(
                content=[
                    {"type": "thinking", "thinking": "..."},
                    {"type": "text", "text": "It is 42."},
                ]
            ),
        ]
        assert _extract_final_answer(msgs) == "It is 42."

    def test_skips_aimessage_with_only_tool_calls(self) -> None:
        # Tool-call AI messages have no user-facing text; finalize should
        # walk past them to the next AIMessage.
        msg_with_tools = AIMessage(content="")
        msg_with_tools.tool_calls = [{"name": "search", "args": {"q": "x"}, "id": "abc"}]
        msgs = [
            HumanMessage(content="q"),
            msg_with_tools,
            AIMessage(content=[{"type": "text", "text": "Final."}]),
        ]
        assert _extract_final_answer(msgs) == "Final."

    def test_returns_empty_when_no_text_present(self) -> None:
        msgs = [
            AIMessage(content=[{"type": "thinking", "thinking": "..."}]),
        ]
        assert _extract_final_answer(msgs) == ""


# ---------------------------------------------------------------------------
# query route extractor (catches API-layer regression)
# ---------------------------------------------------------------------------


class TestQueryRouteExtractor:
    @staticmethod
    def _load_extractor():
        # Imported lazily so the test module doesn't pull in FastAPI at
        # collection time when running the unit subset.
        module = importlib.import_module("retrieval_agent.api.routes.query")
        return module._extract_answer_from_state

    def test_strips_metadata_and_handles_list_content(self) -> None:
        extract = self._load_extractor()
        state = {
            "messages": [
                HumanMessage(content="q"),
                AIMessage(
                    content=[
                        {"type": "thinking", "thinking": "..."},
                        {
                            "type": "text",
                            "text": f"The answer is 42.\n\n{_METADATA_TAIL}",
                        },
                    ]
                ),
            ]
        }
        result = extract(state)
        assert result == "The answer is 42."
        assert "<agent_metadata>" not in result


# ---------------------------------------------------------------------------
# flatten_ai_message_content — pins the AG-UI MESSAGES_SNAPSHOT regression
# ---------------------------------------------------------------------------


class TestFlattenAiMessageContent:
    """ag-ui-langgraph's MESSAGES_SNAPSHOT serializer takes only the *first*
    text block of a list-form AIMessage, dropping every later text fragment.
    With reasoning_effort enabled, langchain-litellm 0.6.4 emits one chunk
    per delta wrapped as ``[{thinking}, {text}]`` — after merge the message
    has multiple interleaved text blocks. The user-visible result is that
    streamed text appears, then disappears at run-end. Flattening here gives
    the snapshot a plain string."""

    def test_string_content_is_returned_unchanged(self) -> None:
        msg = AIMessage(content="hello")
        out = flatten_ai_message_content(msg)
        assert out is msg
        assert out.content == "hello"

    def test_flattens_interleaved_thinking_and_text_blocks(self) -> None:
        # The shape AIMessageChunk merge produces under reasoning_effort.
        msg = AIMessage(
            content=[
                {"type": "thinking", "thinking": "let me reason..."},
                {"type": "text", "text": "Hello"},
                {"type": "thinking", "thinking": "more thinking"},
                {"type": "text", "text": "! How can I help?"},
            ]
        )
        out = flatten_ai_message_content(msg)
        assert isinstance(out.content, str)
        assert out.content == "Hello! How can I help?"

    def test_preserves_tool_calls_and_additional_kwargs(self) -> None:
        msg = AIMessage(
            content=[{"type": "text", "text": "calling tool"}],
            additional_kwargs={"reasoning_content": "thought process"},
            tool_calls=[{"name": "search", "args": {"q": "x"}, "id": "abc"}],
        )
        out = flatten_ai_message_content(msg)
        assert out.content == "calling tool"
        assert out.additional_kwargs["reasoning_content"] == "thought process"
        assert len(out.tool_calls) == 1
        assert out.tool_calls[0]["name"] == "search"
        assert out.tool_calls[0]["id"] == "abc"

    def test_empty_list_becomes_empty_string(self) -> None:
        out = flatten_ai_message_content(AIMessage(content=[]))
        assert out.content == ""

    def test_thinking_only_list_becomes_empty_string(self) -> None:
        out = flatten_ai_message_content(
            AIMessage(content=[{"type": "thinking", "thinking": "..."}])
        )
        assert out.content == ""
