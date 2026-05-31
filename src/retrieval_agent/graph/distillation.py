"""State distillation — sliding context compression for LLM invocations.

Compresses the message list into a token-budget-aware view using three zones:

- **Hot (Zone A):** Current user turn — kept verbatim.
- **Warm (Zone B):** Previous ``warm_turns`` turns — Q&A preserved, tool
  results truncated, reflect checkpoints dropped.
- **Cold (Zone C):** Everything older — replaced with a deterministic
  summary of key question-answer pairs.

The **checkpointer retains full unmodified history**.  This module only
controls what the LLM *sees* on each invocation.
"""

from __future__ import annotations

from dataclasses import dataclass

import structlog
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)

logger = structlog.get_logger()

# Internal message names injected by graph nodes — not real user messages.
_INTERNAL_MSG_NAMES: frozenset[str] = frozenset(
    {
        "system_reflect",  # reflect checkpoint
        "document_metadata",  # document metadata
        "system_tool_recovery",
    }
)

_DISTILLATION_NOTICE_NAME = "state_distillation_notice"

# Approximate chars-per-token ratio for fast estimation.
# Using 4 chars/token (standard for English + code mix).
_CHARS_PER_TOKEN = 4


# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------


@dataclass
class DistillationResult:
    """Result of message distillation for observability."""

    messages: list[BaseMessage]
    original_count: int
    distilled_count: int
    hot_count: int
    warm_count: int
    cold_count: int
    cold_summary_chars: int
    original_approx_tokens: int
    distilled_approx_tokens: int


@dataclass
class _TurnBoundary:
    """Marks a single user turn in the message list."""

    start_idx: int
    end_idx: int  # exclusive


# ---------------------------------------------------------------------------
# Token estimation
# ---------------------------------------------------------------------------


def _estimate_tokens(messages: list[BaseMessage]) -> int:
    """Fast approximate token count for a message list.

    Uses langchain_core's count_tokens_approximately when available,
    falls back to char-based estimation.
    """
    try:
        from langchain_core.messages.utils import count_tokens_approximately

        return count_tokens_approximately(messages)
    except (ImportError, Exception):
        total_chars = 0
        for msg in messages:
            content = msg.content
            if isinstance(content, str):
                total_chars += len(content)
            elif isinstance(content, list):
                for item in content:
                    if isinstance(item, dict):
                        total_chars += len(str(item.get("text", "")))
                    else:
                        total_chars += len(str(item))
            total_chars += 10  # overhead per message (role, separators)
        return max(1, total_chars // _CHARS_PER_TOKEN)


def _estimate_single_msg_tokens(msg: BaseMessage) -> int:
    """Estimate tokens for a single message."""
    return _estimate_tokens([msg])


# ---------------------------------------------------------------------------
# Turn boundary detection
# ---------------------------------------------------------------------------


def _is_real_human_message(msg: BaseMessage) -> bool:
    """Return True for genuine user messages (not system-injected)."""
    if not isinstance(msg, HumanMessage):
        return False
    name = getattr(msg, "name", None)
    if name and name in _INTERNAL_MSG_NAMES:
        return False
    return True


def _find_turn_boundaries(messages: list[BaseMessage]) -> list[_TurnBoundary]:
    """Identify user-turn boundaries in the message list.

    Each turn starts at a real HumanMessage and extends until the next
    real HumanMessage (exclusive) or end of list.
    """
    starts: list[int] = []
    for i, msg in enumerate(messages):
        if _is_real_human_message(msg):
            starts.append(i)

    if not starts:
        return [_TurnBoundary(start_idx=0, end_idx=len(messages))]

    boundaries: list[_TurnBoundary] = []
    for j, start in enumerate(starts):
        end = starts[j + 1] if j + 1 < len(starts) else len(messages)
        boundaries.append(_TurnBoundary(start_idx=start, end_idx=end))

    # Messages before the first HumanMessage (system setup, etc.)
    if starts[0] > 0:
        boundaries.insert(0, _TurnBoundary(start_idx=0, end_idx=starts[0]))

    return boundaries


# ---------------------------------------------------------------------------
# Zone processing
# ---------------------------------------------------------------------------


def _is_document_metadata(msg: BaseMessage) -> bool:
    """Check if message is the document_metadata injected by agent node."""
    return isinstance(msg, HumanMessage) and getattr(msg, "name", None) == "document_metadata"


def _compress_warm_messages(
    messages: list[BaseMessage],
    max_tool_result_chars: int,
) -> list[BaseMessage]:
    """Compress messages from warm-zone turns.

    - HumanMessage (real user): kept verbatim
    - AIMessage (final answer, no tool_calls): kept verbatim
    - AIMessage (with tool_calls): kept — but any tool_call whose paired
      ToolMessage is dropped below (non-retrieval) is scrubbed from the
      ``tool_calls`` list to preserve the provider's
      tool_use/tool_result pairing invariant. If that empties the
      AIMessage (no surviving tool_calls AND no substantive content),
      the AIMessage is dropped entirely. Anthropic and Vertex both 400
      on an AIMessage carrying an orphaned tool_use.
    - ToolMessage (non-retrieval): dropped — UI / internal payloads
      (``analyze_and_plan``, ``request_clarification``) shouldn't
      re-enter the next turn's prompt as retrieval context.
    - ToolMessage (other): content truncated to ``max_tool_result_chars``
    - SystemMessage with reflect-checkpoint names: dropped
    - HumanMessage (document_metadata): kept
    - HumanMessage (system_tool_recovery): dropped
    """
    # Lazy import — retrieval_graph transitively imports distillation.
    from .retrieval_graph import _NON_RETRIEVAL_TOOLS

    # Pass 1: collect tool_call_ids whose ToolMessage will be dropped so
    # we can scrub the matching tool_use entry off the preceding
    # AIMessage in pass 2. Scanning the list twice is O(n) and keeps the
    # compression loop linear instead of O(n·m) lookahead.
    dropped_tool_call_ids: set[str] = set()
    for msg in messages:
        if (
            isinstance(msg, ToolMessage)
            and (getattr(msg, "name", None) or "") in _NON_RETRIEVAL_TOOLS
        ):
            tc_id = getattr(msg, "tool_call_id", "") or ""
            if tc_id:
                dropped_tool_call_ids.add(tc_id)

    compressed: list[BaseMessage] = []
    for msg in messages:
        name = getattr(msg, "name", None)

        if isinstance(msg, SystemMessage):
            if name in ("system_reflect",):
                continue
            compressed.append(msg)
            continue

        if isinstance(msg, HumanMessage):
            if name in ("system_tool_recovery",):
                continue
            compressed.append(msg)
            continue

        if isinstance(msg, ToolMessage):
            if (name or "") in _NON_RETRIEVAL_TOOLS:
                continue
            content = msg.content if isinstance(msg.content, str) else str(msg.content)
            if len(content) > max_tool_result_chars:
                truncated = content[:max_tool_result_chars] + f"… [{len(content):,} chars total]"
                compressed.append(
                    ToolMessage(
                        content=truncated,
                        tool_call_id=getattr(msg, "tool_call_id", ""),
                        name=getattr(msg, "name", ""),
                    )
                )
            else:
                compressed.append(msg)
            continue

        if isinstance(msg, AIMessage):
            tool_calls = list(getattr(msg, "tool_calls", None) or [])
            if not tool_calls or not dropped_tool_call_ids:
                # Fast path: no tool_calls to consider, or nothing to scrub.
                compressed.append(msg)
                continue

            surviving = [tc for tc in tool_calls if tc.get("id", "") not in dropped_tool_call_ids]
            if len(surviving) == len(tool_calls):
                compressed.append(msg)
                continue

            content = msg.content
            has_text = (isinstance(content, str) and content.strip()) or (
                isinstance(content, list) and len(content) > 0
            )
            if not surviving and not has_text:
                # AIMessage was pure tool-call intent (empty content +
                # only non-retrieval calls). Dropping the whole thing is
                # the only valid move — an AIMessage with an empty
                # ``tool_calls`` list and empty content is meaningless to
                # the LLM and reads as a stray assistant turn.
                continue

            # Rebuild with scrubbed tool_calls. ``additional_kwargs`` and
            # ``response_metadata`` are tracing/observability metadata —
            # the checkpointer keeps the unmodified AIMessage in
            # full-fidelity state; this is the per-invocation compressed
            # view only.
            compressed.append(
                AIMessage(
                    content=content,
                    tool_calls=surviving,
                )
            )
            continue

        compressed.append(msg)

    return compressed


def _build_cold_summary(
    messages: list[BaseMessage],
    max_chars: int,
) -> str:
    """Build a deterministic summary of cold-zone messages.

    Extracts real user questions and final AI answers (the Q&A pairs)
    and formats them as a compact conversation digest.
    """
    qa_pairs: list[tuple[str, str]] = []
    current_question = ""

    for msg in messages:
        if _is_real_human_message(msg):
            content = msg.content
            if isinstance(content, str):
                current_question = content.strip()
            elif isinstance(content, list):
                text_parts = [
                    item.get("text", "") if isinstance(item, dict) else str(item)
                    for item in content
                ]
                current_question = " ".join(p.strip() for p in text_parts if p.strip())
            continue

        if isinstance(msg, AIMessage) and not getattr(msg, "tool_calls", None):
            content = msg.content
            if isinstance(content, str) and content.strip() and current_question:
                answer = content.strip()
                if len(answer) > 300:
                    answer = answer[:300] + "…"
                qa_pairs.append((current_question[:200], answer))
                current_question = ""

    if not qa_pairs:
        return ""

    lines: list[str] = ["Earlier in this conversation:"]
    total_chars = len(lines[0])
    for q, a in qa_pairs:
        entry = f"- Q: {q}\n  A: {a}"
        if total_chars + len(entry) > max_chars:
            break
        lines.append(entry)
        total_chars += len(entry)

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Main distillation function
# ---------------------------------------------------------------------------


def distill_messages(
    messages: list[BaseMessage],
    *,
    max_tokens: int = 50_000,
    warm_turns: int = 2,
    warm_tool_result_chars: int = 500,
    cold_summary_max_chars: int = 2000,
    include_notice: bool = True,
) -> DistillationResult:
    """Compress a message list into a token-budget-aware view.

    The checkpointer retains the full message history.  This function
    returns a *view* that the LLM sees.

    Args:
        messages: Full message list from graph state.
        max_tokens: Target token budget for the output.
        warm_turns: Number of recent turns to keep with selective compression.
        warm_tool_result_chars: Max chars per ToolMessage in warm zone.
        cold_summary_max_chars: Max chars for the cold-zone summary.
        include_notice: Prepend a notice telling the LLM about compression.

    Returns:
        DistillationResult with the compressed message list and metrics.
    """
    original_count = len(messages)
    original_tokens = _estimate_tokens(messages)

    # Short-circuit: if already under budget, return as-is
    if original_tokens <= max_tokens:
        return DistillationResult(
            messages=messages,
            original_count=original_count,
            distilled_count=original_count,
            hot_count=original_count,
            warm_count=0,
            cold_count=0,
            cold_summary_chars=0,
            original_approx_tokens=original_tokens,
            distilled_approx_tokens=original_tokens,
        )

    turn_boundaries = _find_turn_boundaries(messages)
    real_turn_count = sum(
        1
        for tb in turn_boundaries
        if any(
            _is_real_human_message(messages[i])
            for i in range(tb.start_idx, min(tb.start_idx + 1, tb.end_idx))
        )
    )

    # If only 1 real turn (current turn only), nothing to compress
    if real_turn_count <= 1:
        return DistillationResult(
            messages=messages,
            original_count=original_count,
            distilled_count=original_count,
            hot_count=original_count,
            warm_count=0,
            cold_count=0,
            cold_summary_chars=0,
            original_approx_tokens=original_tokens,
            distilled_approx_tokens=original_tokens,
        )

    # Classify turns into zones.
    # Turn boundaries with real HumanMessages:
    real_turn_indices: list[int] = []
    for j, tb in enumerate(turn_boundaries):
        if any(
            _is_real_human_message(messages[i])
            for i in range(tb.start_idx, min(tb.start_idx + 1, tb.end_idx))
        ):
            real_turn_indices.append(j)

    # Hot: last real turn
    hot_turn_idx = real_turn_indices[-1] if real_turn_indices else len(turn_boundaries) - 1

    # Warm: previous warm_turns real turns
    warm_turn_indices: list[int] = []
    if len(real_turn_indices) >= 2:
        warm_candidates = real_turn_indices[:-1]  # all except the last (hot)
        warm_turn_indices = warm_candidates[-warm_turns:]

    # Cold: everything before warm zone
    cold_end_idx = (
        turn_boundaries[warm_turn_indices[0]].start_idx
        if warm_turn_indices
        else turn_boundaries[hot_turn_idx].start_idx
    )

    # --- Build distilled message list ---
    distilled: list[BaseMessage] = []

    # Zone C: Cold summary
    cold_messages = messages[:cold_end_idx]
    cold_summary = ""
    cold_count = len(cold_messages)
    if cold_messages:
        cold_summary = _build_cold_summary(cold_messages, cold_summary_max_chars)
        if cold_summary:
            distilled.append(SystemMessage(content=cold_summary, name="state_distillation_summary"))

    # Zone B: Warm turns (compressed)
    warm_start = cold_end_idx
    warm_end = turn_boundaries[hot_turn_idx].start_idx
    warm_messages_raw = messages[warm_start:warm_end]
    warm_compressed = _compress_warm_messages(warm_messages_raw, warm_tool_result_chars)
    warm_count = len(warm_messages_raw)
    distilled.extend(warm_compressed)

    # Zone A: Hot turn (verbatim)
    hot_messages = messages[turn_boundaries[hot_turn_idx].start_idx :]
    hot_count = len(hot_messages)
    distilled.extend(hot_messages)

    # Prepend distillation notice if requested
    if include_notice and (cold_summary or warm_count > 0):
        notice = (
            "Note: Conversation history has been compressed to stay within context limits. "
            "Older tool results are summarised. If you need specific details from earlier "
            "in the conversation, re-search for them."
        )
        distilled.insert(0, SystemMessage(content=notice, name=_DISTILLATION_NOTICE_NAME))

    distilled_tokens = _estimate_tokens(distilled)

    # If STILL over budget after zone processing, progressively shrink warm zone
    if distilled_tokens > max_tokens and warm_compressed:
        reduced_chars = max(100, warm_tool_result_chars // 2)
        warm_compressed = _compress_warm_messages(warm_messages_raw, reduced_chars)
        distilled = []
        if cold_summary:
            distilled.append(SystemMessage(content=cold_summary, name="state_distillation_summary"))
        distilled.extend(warm_compressed)
        distilled.extend(hot_messages)
        if include_notice:
            distilled.insert(
                0,
                SystemMessage(
                    content=(
                        "Note: Conversation history has been aggressively compressed. "
                        "Older tool results are heavily truncated. Re-search if you need earlier details."
                    ),
                    name=_DISTILLATION_NOTICE_NAME,
                ),
            )
        distilled_tokens = _estimate_tokens(distilled)

    return DistillationResult(
        messages=distilled,
        original_count=original_count,
        distilled_count=len(distilled),
        hot_count=hot_count,
        warm_count=warm_count,
        cold_count=cold_count,
        cold_summary_chars=len(cold_summary),
        original_approx_tokens=original_tokens,
        distilled_approx_tokens=distilled_tokens,
    )
