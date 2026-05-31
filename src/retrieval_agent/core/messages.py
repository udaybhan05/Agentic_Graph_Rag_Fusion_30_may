"""Message-content utilities shared across the graph and API layers.

This module is intentionally a *leaf* — it has no project imports — so it
can be used safely from both ``api/helpers.py`` (route layer) and
``graph/nodes/finalize.py`` without creating an import cycle through the
graph compilation path.

It hosts two concerns that need to stay in lockstep:

1. **Coercing LangChain message content to flat text.**  Anthropic Claude
   with extended thinking and several Vertex AI flows return
   ``AIMessage.content`` as a *list of content blocks* (``thinking`` +
   ``text`` blocks).  Naïve ``isinstance(content, str)`` checks silently
   drop the user-facing text, breaking the ``<agent_metadata>`` parsing
   pipeline.

2. **Stripping the ``<agent_metadata>`` tag.**  The agent appends a
   ``<agent_metadata>…</agent_metadata>`` block on its final answer for
   observability.  The block must be removed before the text is shown to
   the user or persisted as a conversation title.
"""

from __future__ import annotations

import re
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

#: Regex that matches the structured ``<agent_metadata>…</agent_metadata>``
#: block emitted by the agent on its final answer.  Compiled once and
#: re-used by both the API helpers and the streaming filter so behaviour
#: stays in sync.
_AGENT_METADATA_RE = re.compile(
    r"<agent_metadata>.*?</agent_metadata>\s*",
    re.IGNORECASE | re.DOTALL,
)


def slice_current_turn_messages[M: BaseMessage](messages: list[M]) -> list[M]:
    """Return the slice of ``messages`` belonging to the current turn.

    The "current turn" is defined as every message from (and including)
    the last :class:`HumanMessage` to the end of the list.  On the first
    turn of a fresh thread this is the whole list; on follow-up turns of
    a persisted thread it excludes all prior turns' AIMessage/ToolMessage
    history.

    Why this matters: observability helpers (judge tool-trace builder,
    intent/source/tool_round derivation in finalize) operate on a
    per-turn basis.  LangGraph's ``add_messages`` reducer and the
    thread-level checkpointer both accumulate the full history, so
    naïvely scanning ``state["messages"]`` on turn N sees turn 1..N-1
    artefacts too — which is what produced the 018 judge-fabrication
    regression where the parallel judge was shown stale ToolMessages
    from earlier turns instead of the current turn's tool trace.

    Returns the input list (not a copy) when no :class:`HumanMessage` is
    found, so callers can treat the result as "the whole conversation".
    """
    last_human_idx = -1
    for idx, msg in enumerate(messages):
        if isinstance(msg, HumanMessage):
            last_human_idx = idx
    if last_human_idx < 0:
        return messages
    return messages[last_human_idx:]


def coerce_message_text(content: Any) -> str:
    """Coerce a LangChain message ``content`` payload to a flat string.

    LangChain represents ``AIMessage.content`` as either:
    - a plain ``str`` (most providers, simple completion responses), or
    - a ``list`` of *content blocks* — used by Anthropic Claude with
      extended thinking (``thinking`` blocks + ``text`` blocks) and by
      some Vertex AI multimodal flows (``image`` / ``tool_use`` blocks).

    The agent emits the ``<agent_metadata>`` tag inside the *text* of the
    final AI message; without flattening list-form content, downstream
    parsers (``parse_agent_metadata`` in finalize, ``_extract_answer_*``
    in API routes) silently drop the tag and fall back to heuristics.

    Returns:
        The concatenated text of all ``text`` blocks in source order.
        ``thinking`` / ``tool_use`` / ``image`` blocks are intentionally
        skipped — the user-facing answer lives in ``text`` blocks only.
        Returns an empty string for ``None`` / unsupported shapes.
    """
    if content is None:
        return ""

    if isinstance(content, str):
        return content

    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
                continue
            if isinstance(block, dict):
                # LangChain content-block shape: {"type": "text", "text": "..."}
                block_type = block.get("type")
                if block_type and block_type != "text":
                    continue
                text = block.get("text")
                if isinstance(text, str) and text:
                    parts.append(text)
                continue
            # AG-UI multimodal Pydantic shape: TextInputContent / ImageInputContent /
            # AudioInputContent / DocumentInputContent / BinaryInputContent. Same
            # semantic as the dict branch — we only keep ``type == "text"`` blocks
            # so the user-facing prompt is preserved while images/audio/etc are
            # dropped from the flat-text projection.
            block_type = getattr(block, "type", None)
            if block_type and block_type != "text":
                continue
            text = getattr(block, "text", None)
            if isinstance(text, str) and text:
                parts.append(text)
        return "".join(parts)

    return str(content)


def flatten_ai_message_content(msg: AIMessage) -> AIMessage:
    """Return ``msg`` with list-form ``content`` flattened to a plain string.

    langchain-litellm 0.6.4 wraps streamed deltas in content blocks when the
    provider emits ``reasoning_content`` (Claude extended thinking, Vertex
    Gemini thinking). After chunk merge the AIMessage carries an interleaved
    list ``[{thinking}, {text}, {thinking}, {text}, ...]``. ag-ui-langgraph's
    MESSAGES_SNAPSHOT only takes the *first* text block, dropping the rest —
    the FE wipes the just-streamed answer at run-end. Flattening here keeps
    snapshot content aligned with what the user already saw streaming, while
    leaving ``additional_kwargs['reasoning_content']`` and ``usage_metadata``
    intact for cost/token aggregation downstream.
    """
    if isinstance(msg.content, str):
        return msg
    return msg.model_copy(update={"content": coerce_message_text(msg.content)})
