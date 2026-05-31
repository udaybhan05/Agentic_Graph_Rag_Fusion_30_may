"""Reflect node — deterministic checkpoint between tool rounds.

Injects a structured summary of the latest tool batch (status, counts,
relevance scores, actionable hints, remaining round budget) as an
internal SystemMessage.  No LLM call: the agent node consumes this
checkpoint directly when deciding the next round.
"""

import structlog
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from ...observability.attributes import add_node_attributes, capture_current_span
from ..state import RetrievalState

logger = structlog.get_logger()

# Max chars per tool result shown in the checkpoint summary.
# Full results are still in the conversation — this is just the preview.
_MAX_PREVIEW_CHARS = 300


# Tools whose results are zero-cost reasoning (don't count as rounds).
# Uses the same config-driven set as retrieval_graph to avoid duplication.
def _get_zero_cost_tools() -> set[str]:
    from ..retrieval_graph import _ZERO_COST_TOOLS

    return _ZERO_COST_TOOLS


def _get_max_rounds() -> int:
    from ..retrieval_graph import MAX_TOOL_ITERATIONS

    return MAX_TOOL_ITERATIONS


# Name used on the injected internal message so other parts of the graph
# can distinguish it from real user messages.
CHECKPOINT_MSG_NAME = "system_reflect"


def _count_productive_rounds(messages: list) -> int:
    """Count productive tool-calling rounds in the current user turn.

    Only scans from the last *real* HumanMessage forward (ignoring
    checkpoint messages injected by this node).
    """
    last_human_idx = -1
    for i, msg in enumerate(messages):
        if isinstance(msg, HumanMessage) and getattr(msg, "name", None) != CHECKPOINT_MSG_NAME:
            last_human_idx = i

    scope = messages[last_human_idx:] if last_human_idx >= 0 else messages

    count = 0
    for msg in scope:
        if isinstance(msg, AIMessage) and hasattr(msg, "tool_calls") and msg.tool_calls:
            names = {tc.get("name", "") for tc in msg.tool_calls}
            if names - _get_zero_cost_tools():
                count += 1
    return count


def _build_deterministic_checkpoint(
    latest_meta_by_tool: dict[str, dict],
    recent_tool_names: list[str],
    rounds_used: int,
    max_rounds: int,
    repeated_tools: dict[str, dict],
) -> str:
    """Build an enriched deterministic checkpoint from structured tool metadata.

    Formats tool_output_metas into human-readable structured summaries with
    coverage assessment and actionable hints, giving the agent (Sonnet) all the
    information it needs to decide whether to continue without a reflection LLM call.

    ``repeated_tools`` maps a tool id to its prior meta when the freshly-
    executed call returned the *same* sources as a previous call on this
    turn (via matching ``sources_digest``). The checkpoint surfaces this
    so the agent can finalize instead of running the same query twice.
    """
    lines: list[str] = []

    if latest_meta_by_tool:
        lines.append("Tool execution summary:")
        for tool_name in recent_tool_names:
            meta = latest_meta_by_tool.get(tool_name)
            if meta is None:
                lines.append(f"  • {tool_name}: no metadata available")
                continue

            status = meta.get("status", "unknown")
            count = meta.get("result_count", 0)
            score = meta.get("max_relevance_score", 0.0)
            latency = meta.get("latency_ms", 0)
            detail = meta.get("error_detail", "")
            digest = meta.get("sources_digest", "")

            status_icon = {"success": "OK", "empty": "EMPTY", "error": "ERROR"}.get(
                status,
                status.upper(),
            )
            parts = [f"status={status_icon}, results={count}, latency={latency}ms"]
            if score > 0:
                parts.append(f"top_score={score:.2f}")
            if digest:
                parts.append(f"sources_digest={digest}")
            if detail:
                parts.append(f"detail={detail[:120]}")
            lines.append(f"  • {tool_name}: {', '.join(parts)}")
    else:
        lines.append("No structured tool metadata available for this round.")

    # Actionable hints based on metadata
    hints: list[str] = []
    for tool_name in recent_tool_names:
        meta = latest_meta_by_tool.get(tool_name, {})
        status = meta.get("status", "")
        count = meta.get("result_count", 0)
        score = meta.get("max_relevance_score", 0.0)
        fallbacks = meta.get("fallback_tools", [])

        if status == "error":
            hint = f"  - {tool_name} errored"
            if fallbacks:
                hint += f" → consider fallback: {', '.join(fallbacks)}"
            hints.append(hint)
        elif status == "empty":
            hint = f"  - {tool_name} returned 0 results"
            if fallbacks:
                hint += f" → try: {', '.join(fallbacks)}"
            else:
                hint += " → consider broadening the query"
            hints.append(hint)
        elif status == "success" and count < 5:
            hints.append(
                f"  - {tool_name} returned only {count} results"
                " → consider broadening if evidence feels thin",
            )
        if score > 0 and score < 0.3:
            hints.append(
                f"  - {tool_name} top relevance score is low ({score:.2f})"
                " → results may not be well-matched",
            )

    # Repeated-result warnings (018 §5.6). A single entry per repeated tool
    # is enough; the checkpoint is already the loudest surface the agent sees.
    if repeated_tools:
        hints.append("")
        for tool_name, prior_meta in repeated_tools.items():
            prior_query = str(prior_meta.get("query", ""))
            prior_digest = str(prior_meta.get("sources_digest", ""))
            hint = (
                f"  - {tool_name} already returned the same sources "
                f"(sources_digest={prior_digest}) for query "
                f'"{prior_query[:80]}" earlier this turn.'
                " Do NOT re-run it with the same query —"
                " either answer now from the evidence you already have, or"
                " issue a meaningfully different query / switch tools."
            )
            hints.append(hint)

    if hints:
        lines.append("\nActionable hints:")
        lines.extend(hints)

    rounds_left = max(0, max_rounds - rounds_used)
    if rounds_left == 0:
        lines.append("\nBudget exhausted — you MUST write the final answer now.")
    elif rounds_left == 1:
        lines.append("\n1 round remaining — make it count or answer now.")

    return "\n".join(lines)


async def reflect_node(state: RetrievalState) -> dict:
    """Inject a deterministic reflection checkpoint after tool results.

    The checkpoint message contains:
    1. A concise preview of each tool result (truncated).
    2. Structured per-tool status / result count / relevance summary.
    3. Actionable hints when a tool errored, returned empty, or thin.
    4. Remaining round budget.

    Returns:
        Partial state update with a single internal checkpoint message.
        Returns ``{}`` if there are no tool results to reflect on.
    """
    node_span = capture_current_span()
    messages: list = state.get("messages", [])

    # Walk backwards from the end to collect the latest batch of tool results.
    tool_summaries: list[str] = []
    recent_tool_names: list[str] = []
    for msg in reversed(messages):
        if isinstance(msg, ToolMessage):
            name = getattr(msg, "name", "unknown")
            content = msg.content if isinstance(msg.content, str) else str(msg.content)
            preview = content[:_MAX_PREVIEW_CHARS]
            if len(content) > _MAX_PREVIEW_CHARS:
                preview += f"… ({len(content):,} chars total)"
            tool_summaries.insert(0, f"  • {name}: {preview}")
            recent_tool_names.insert(0, name)
        elif isinstance(msg, AIMessage):
            # Stop once we hit the AI message that triggered these tools.
            break

    if not tool_summaries:
        return {}

    # Pull structured quality metadata for this batch (if available).
    all_metas = state.get("tool_output_metas", [])
    latest_meta_by_tool: dict[str, dict] = {}
    for meta in reversed(all_metas):
        tool_id = str(meta.get("tool_id", ""))
        if tool_id and tool_id in recent_tool_names and tool_id not in latest_meta_by_tool:
            latest_meta_by_tool[tool_id] = meta

    # Detect "we just re-ran a tool and got identical sources" (018 §5.6).
    # For each tool in the latest batch we look for a PRIOR meta (same tool id)
    # with the same non-empty ``sources_digest`` earlier on the turn. The
    # reducer is append-only, so indexing by identity (Python ``is``) lets
    # us skip exactly the latest entry without risking a content-based
    # misidentification when two later calls happen to share a digest.
    repeated_tools: dict[str, dict] = {}
    for tool_name, latest_meta in latest_meta_by_tool.items():
        digest = str(latest_meta.get("sources_digest", ""))
        if not digest:
            continue
        for prior in all_metas:
            if prior is latest_meta:
                continue
            if not isinstance(prior, dict):
                continue
            if prior.get("tool_id") != tool_name:
                continue
            if str(prior.get("sources_digest", "")) == digest:
                repeated_tools[tool_name] = prior
                break

    max_rounds = _get_max_rounds()
    rounds_used = _count_productive_rounds(messages)
    rounds_left = max(0, max_rounds - rounds_used)

    fallback_hints: list[str] = []
    for tool_name in recent_tool_names:
        meta = latest_meta_by_tool.get(tool_name, {})
        if meta.get("status") in ("empty", "error") and meta.get("fallback_tools"):
            fallback_hints.append(f"- {tool_name} -> {', '.join(meta.get('fallback_tools', []))}")

    checkpoint_body = _build_deterministic_checkpoint(
        latest_meta_by_tool,
        recent_tool_names,
        rounds_used,
        max_rounds,
        repeated_tools,
    )

    fallback_block = ""
    if fallback_hints:
        fallback_block = (
            "\nDeterministic fallback hints (from tool config):\n"
            + "\n".join(fallback_hints)
            + "\n"
        )

    checkpoint = (
        f"[CHECKPOINT — Round {rounds_used}/{max_rounds}. "
        f"{rounds_left} remaining.]\n\n"
        f"Results received:\n{chr(10).join(tool_summaries)}\n\n"
        f"{checkpoint_body}\n"
        f"{fallback_block}"
        "If evidence is sufficient, write the final response now. "
        "If not, run a focused next tool round only."
    )

    add_node_attributes(
        "reflect",
        span=node_span,
        **{
            "reflect.rounds_used": rounds_used,
            "reflect.rounds_left": rounds_left,
            "reflect.batch_size": len(tool_summaries),
            "reflect.repeated_tool_count": len(repeated_tools),
            "reflect.repeated_tools": ",".join(sorted(repeated_tools)) if repeated_tools else "",
        },
    )

    logger.info(
        "reflect_checkpoint_injected",
        rounds_used=rounds_used,
        rounds_left=rounds_left,
        tool_results_count=len(tool_summaries),
        repeated_tools=sorted(repeated_tools) if repeated_tools else [],
    )

    return {
        "messages": [
            SystemMessage(content=checkpoint, name=CHECKPOINT_MSG_NAME),
        ],
    }
