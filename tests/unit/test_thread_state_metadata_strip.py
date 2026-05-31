"""Pin: ``<agent_metadata>`` envelope is stripped before serving thread
history to the FE.

Bug observed in K8s on 2026-05-06 (correlation c7ef0919): the agent's
final answer was emitted with a valid ``<agent_metadata>`` block (the
streaming path stripped it via AgentMetadataStripper), but on
conversation reload the FE re-fetched history via
``/api/glass-box/threads/{thread_id}/state`` which serialised the raw
checkpoint via ``model_dump()`` — the FE then rendered
``<agent_metadata>...</agent_metadata>`` as visible chat text.

These tests pin the FE-facing serialisation helper so the same scrub
happens on the history path that already happens on the streaming path
and on MESSAGES_SNAPSHOT events.
"""

from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage

from retrieval_agent.api.routes.conversations import _serialise_messages_for_fe


class TestSerialiseMessagesForFE:
    """``_serialise_messages_for_fe`` strips ``<agent_metadata>`` from
    AIMessage content while leaving HumanMessage and other shapes
    untouched."""

    def test_strips_agent_metadata_from_string_content(self) -> None:
        ai = AIMessage(
            content=(
                "Here's the slide structure.\n\n"
                "<agent_metadata>\n"
                "<confidence>high</confidence>\n"
                "<grounding>fully_grounded</grounding>\n"
                "<reasoning>Provided structure based on prior research.</reasoning>\n"
                "</agent_metadata>"
            ),
            id="msg-1",
        )
        out = _serialise_messages_for_fe([ai])
        assert len(out) == 1
        assert "<agent_metadata>" not in out[0]["content"]
        assert out[0]["content"].startswith("Here's the slide structure.")

    def test_strips_empty_agent_metadata_block(self) -> None:
        # User-reported shape: outer tags with empty content between.
        # The streaming stripper consumed inner content; the history
        # path didn't see the inner content at all but still has both
        # outer tags. The regex must catch this too.
        ai = AIMessage(
            content="Just type /create-presentation\n\n<agent_metadata>\n\n</agent_metadata>",
            id="msg-1",
        )
        out = _serialise_messages_for_fe([ai])
        assert "<agent_metadata>" not in out[0]["content"]
        assert "</agent_metadata>" not in out[0]["content"]
        assert out[0]["content"].rstrip().endswith("/create-presentation")

    def test_leaves_human_message_content_untouched(self) -> None:
        # Defensive: HumanMessage content is user input — never touch it
        # even if it happens to contain the literal string (e.g. a
        # debugging request). Strip ONLY AIMessages.
        text = "Why does my answer end with <agent_metadata>?"
        human = HumanMessage(content=text, id="msg-1")
        out = _serialise_messages_for_fe([human])
        assert out[0]["content"] == text

    def test_leaves_ai_message_without_metadata_untouched(self) -> None:
        ai = AIMessage(content="No metadata here, just prose.", id="msg-1")
        out = _serialise_messages_for_fe([ai])
        assert out[0]["content"] == "No metadata here, just prose."

    def test_strips_agent_metadata_from_anthropic_block_list(self) -> None:
        # Anthropic Claude with extended thinking returns
        # ``content`` as a list of blocks (text + thinking + tool_use).
        # The metadata tag lives inside a ``text`` block in that case.
        ai = AIMessage(
            content=[
                {"type": "thinking", "thinking": "internal..."},
                {
                    "type": "text",
                    "text": (
                        "Here's the answer.\n\n"
                        "<agent_metadata>\n"
                        "<confidence>medium</confidence>\n"
                        "<grounding>partial</grounding>\n"
                        "<reasoning>...</reasoning>\n"
                        "</agent_metadata>"
                    ),
                },
            ],
            id="msg-1",
        )
        out = _serialise_messages_for_fe([ai])
        text_block = next(b for b in out[0]["content"] if b.get("type") == "text")
        assert "<agent_metadata>" not in text_block["text"]
        assert text_block["text"].startswith("Here's the answer.")
        # Non-text blocks (thinking) pass through untouched.
        thinking_block = next(b for b in out[0]["content"] if b.get("type") == "thinking")
        assert thinking_block["thinking"] == "internal..."

    def test_preserves_message_id_and_other_fields(self) -> None:
        # Anti-regression: the strip must NOT drop fields the FE relies
        # on (id, additional_kwargs, response_metadata, etc.).
        ai = AIMessage(
            content="Answer.\n<agent_metadata>\n<confidence>high</confidence>\n<grounding>fully_grounded</grounding>\n<reasoning>x</reasoning>\n</agent_metadata>",
            id="msg-stable-id",
            additional_kwargs={"lra_span_id": "span-abc"},
        )
        out = _serialise_messages_for_fe([ai])
        assert out[0]["id"] == "msg-stable-id"
        assert out[0]["additional_kwargs"] == {"lra_span_id": "span-abc"}
        assert out[0]["type"] == "ai"

    def test_handles_mixed_message_list(self) -> None:
        msgs = [
            HumanMessage(content="User asked a question", id="h-1"),
            AIMessage(
                content=(
                    "Answer.\n<agent_metadata>\n"
                    "<confidence>low</confidence>\n"
                    "<grounding>partial</grounding>\n"
                    "<reasoning>x</reasoning>\n"
                    "</agent_metadata>"
                ),
                id="a-1",
            ),
            HumanMessage(content="follow-up", id="h-2"),
            AIMessage(content="No metadata.", id="a-2"),
        ]
        out = _serialise_messages_for_fe(msgs)
        assert len(out) == 4
        assert out[0]["content"] == "User asked a question"
        assert "<agent_metadata>" not in out[1]["content"]
        assert out[1]["content"].startswith("Answer.")
        assert out[2]["content"] == "follow-up"
        assert out[3]["content"] == "No metadata."

    def test_case_insensitive_metadata_match(self) -> None:
        # Pydantic / model output occasionally drifts on tag casing.
        # The shared regex is IGNORECASE; pin that the helper preserves
        # that behavior so case-drift doesn't reintroduce the leak.
        ai = AIMessage(
            content=("Answer.\n<AGENT_METADATA>\n<confidence>high</confidence>\n</AGENT_METADATA>"),
            id="msg-1",
        )
        out = _serialise_messages_for_fe([ai])
        assert "AGENT_METADATA" not in out[0]["content"].upper().replace("AGENT_METADATA_TEXT", "")
        assert out[0]["content"].rstrip() == "Answer."
