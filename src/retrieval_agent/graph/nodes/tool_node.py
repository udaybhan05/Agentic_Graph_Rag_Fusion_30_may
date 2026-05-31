"""Tool node – ToolNode wrapper with ContextVar injection and AG-UI events.

Creates a LangGraph ``ToolNode`` with all registered tools and wraps it
in a function that sets request-scoped ``ContextVar``s (user_id,
personal_rag_doc_ids) from the graph state before delegating to the
underlying ``ToolNode``.

The ``ToolNode`` is created lazily (on first call) so that the tool
registry has time to initialise at startup.
"""

import hashlib
import json
import threading
import time
from collections.abc import Mapping
from typing import Any

import structlog
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langgraph.prebuilt import ToolNode

from ...context.request_context import (
    set_current_turn_messages,
    set_current_user_id,
    set_personal_rag_doc_ids,
    set_was_skill_dispatch,
)
from ...observability.attributes import add_node_attributes, capture_current_span
from ...tools import get_tool_registry
from ...tools.registry.models import ToolOutputMeta
from ..state import RetrievalState
from ..subgraphs.agui_wrapper import agui_tool_wrapper

logger = structlog.get_logger()

# ---------------------------------------------------------------------------
# Tool result size capping  (config-driven, per-chunk + overall)
# ---------------------------------------------------------------------------
# Each tool in tools.yaml declares TWO optional caps via ToolMetadata:
#
#   max_chars_per_chunk  — caps each individual result/chunk so that NO
#       result is fully lost.  Parsed from JSON ``results`` arrays.
#   max_result_chars     — overall safety net on the entire ToolMessage
#       content.  Applied AFTER per-chunk capping.
#
# Both default to 0 (no limit).  Retrieval tools (personal_rag, domain
# search) and structured tools (mermaid_chart) leave both at 0 so their
# content is never truncated.  Web tools set explicit values.
#
# Caps are looked up from the tool registry at runtime — no hardcoded
# lists needed.  Adding a new tool with capping is a single YAML change.

# Text fields within each result object that may contain large content.
# Checked in order — the first match is capped.
_CHUNK_TEXT_FIELDS = ("raw_content", "content", "text", "page_content")


def _cap_chunks_in_json(content: str, per_chunk: int) -> tuple[str, bool]:
    """Try to parse *content* as JSON and cap each result's text field.

    Supports two common shapes:
      • ``{"results": [{...}, ...]}``  (personal_rag, tavily_extract)
      • ``[{...}, ...]``               (domain_search, TavilySearch list mode)

    Returns:
        (possibly_modified_content, was_changed)
    """
    import json

    try:
        data = json.loads(content)
    except (json.JSONDecodeError, TypeError):
        return content, False

    # Locate the array of result items
    if isinstance(data, dict) and isinstance(data.get("results"), list):
        items: list[dict] = data["results"]
    elif isinstance(data, list):
        items = data
    else:
        return content, False

    changed = False
    for item in items:
        if not isinstance(item, dict):
            continue
        for field in _CHUNK_TEXT_FIELDS:
            val = item.get(field)
            if isinstance(val, str) and len(val) > per_chunk:
                item[field] = (
                    val[:per_chunk] + f"\n[… chunk truncated from {len(val):,} to "
                    f"{per_chunk:,} chars]"
                )
                changed = True
                break  # only cap the first matching text field per item

    if not changed:
        return content, False

    return json.dumps(data, ensure_ascii=False), True


def _cap_tool_results(result: dict[str, Any]) -> dict[str, Any]:
    """Truncate oversized tool results based on per-tool config.

    Two-phase capping:
      1. **Per-chunk** — parse JSON, cap each result item's text field
         individually.  Ensures no single result is fully lost.
      2. **Overall** — final safety net on the total ToolMessage content.

    Both limits are read from the tool's ``ToolMetadata`` in the registry.
    0 = no limit for either phase.
    """
    messages = result.get("messages", [])
    if not messages:
        return result

    registry = get_tool_registry()

    capped: list[Any] = []
    any_changed = False

    for msg in messages:
        if not isinstance(msg, ToolMessage):
            capped.append(msg)
            continue

        name = getattr(msg, "name", "")
        content = msg.content if isinstance(msg.content, str) else str(msg.content)

        registered = registry.get(name)
        per_chunk = registered.metadata.max_chars_per_chunk if registered else 0
        overall = registered.metadata.max_result_chars if registered else 0

        msg_changed = False

        # Phase 1: per-chunk capping (preserves all results, abbreviates each)
        if per_chunk > 0:
            content, chunk_changed = _cap_chunks_in_json(content, per_chunk)
            if chunk_changed:
                logger.info(
                    "tool_result_chunks_capped",
                    tool=name,
                    max_chars_per_chunk=per_chunk,
                )
                msg_changed = True

        # Phase 2: overall safety cap (after per-chunk, as a final guard)
        if overall > 0 and len(content) > overall:
            original_len = len(content)
            content = (
                content[:overall] + f"\n\n[… content truncated from {original_len:,} to "
                f"{overall:,} chars. Key information should be "
                "above. Use a more specific search if you need more detail.]"
            )
            logger.info(
                "tool_result_overall_truncated",
                tool=name,
                original_chars=original_len,
                truncated_to=overall,
            )
            msg_changed = True

        if msg_changed:
            capped.append(
                ToolMessage(
                    content=content,
                    tool_call_id=msg.tool_call_id,
                    name=msg.name,
                )
            )
            any_changed = True
        else:
            capped.append(msg)

    return {**result, "messages": capped} if any_changed else result


# ---------------------------------------------------------------------------
# Spec 020 — lane-alignment verifier (deterministic)
# ---------------------------------------------------------------------------
#
# This module ships the Phase-2 scaffold (rules 1 & 9 only — both
# pass-through). Rules 3-8 land in Phase 3 (T018-T023, T030, T034, T037).
# See ``specs/020-tool-lane-selection/contracts/verifier-behaviour.md``
# for the full decision matrix.


from dataclasses import dataclass  # noqa: E402
from dataclasses import field as _dc_field  # noqa: E402


@dataclass(frozen=True)
class VerifierDecision:
    """Outcome of comparing pending tool-call paradigms to the declared lane.

    ``action`` names the behaviour ``tool_node_fn`` takes:
      - ``pass``: execute the pending batch as normal
      - ``advisory``: execute the batch AND emit a SystemMessage hint
      - ``advisory_downgraded``: same as ``advisory``, used when the
        required paradigm is not bound in this turn
      - ``short_circuit``: SKIP execution, emit a corrective SystemMessage,
        and let the agent retry in its next round

    ``reason`` is a snake_case tag matching the contract's table so
    Phoenix attributes stay enumerable and not free-form.
    """

    action: str  # pass | advisory | advisory_downgraded | short_circuit
    reason: str
    pending_paradigms: frozenset[str] = _dc_field(default_factory=frozenset)
    required_paradigms: frozenset[str] = _dc_field(default_factory=frozenset)
    available_paradigms: frozenset[str] = _dc_field(default_factory=frozenset)


_LANE_TO_REQUIRED_PARADIGMS: dict[str, frozenset[str]] = {
    "LLM_ONLY": frozenset(),
    "INTERNAL": frozenset({"INTERNAL_KB"}),
    "EXTERNAL": frozenset({"WEB"}),
    "HYBRID": frozenset({"INTERNAL_KB", "WEB"}),
    "UNDETERMINED": frozenset(),
}


def _paradigm_for(tool_id: str) -> str | None:
    """Resolve a tool's paradigm from the registry, or None if unknown."""
    if not tool_id:
        return None
    reg = get_tool_registry().get(tool_id)
    if reg is None:
        return None
    return reg.metadata.paradigm


def _derive_pending_paradigms(pending_calls: list[dict[str, Any]]) -> frozenset[str]:
    """Map pending tool calls to their paradigms (UTILITY excluded).

    Unknown tools are skipped — they'll fail at execution time with a
    clearer error than anything we could produce here (spec-020 R-005).
    """
    out: set[str] = set()
    for call in pending_calls or []:
        name = call.get("name", "") if isinstance(call, dict) else ""
        paradigm = _paradigm_for(name)
        if paradigm is None or paradigm == "UTILITY":
            continue
        out.add(paradigm)
    return frozenset(out)


def _derive_available_paradigms(state_tools: list[dict[str, Any]]) -> frozenset[str]:
    """Map request-time bound tools to their paradigms (UTILITY excluded).

    Used by the verifier auto-downgrade rule: if the declared lane would
    require a paradigm the tenant has not bound, short-circuit is replaced
    by advisory-downgraded.
    """
    out: set[str] = set()
    for entry in state_tools or []:
        name = entry.get("name", "") if isinstance(entry, dict) else ""
        paradigm = _paradigm_for(name)
        if paradigm is None or paradigm == "UTILITY":
            continue
        out.add(paradigm)
    return frozenset(out)


def _verify_lane_alignment(
    pending_calls: list[dict[str, Any]],
    turn_intent: Mapping[str, Any] | None,
    available_tools: list[dict[str, Any]],
    short_circuit_count_this_turn: int = 0,
    short_circuit_confidence_floor: float = 0.7,
) -> VerifierDecision:
    """Spec 020 lane verifier — full decision matrix.

    See ``specs/020-tool-lane-selection/contracts/verifier-behaviour.md``
    for the row-by-row specification. Rules are applied in order; the
    first match wins.

    Args:
        pending_calls: ``AIMessage.tool_calls`` entries about to execute.
        turn_intent: ``state.turn_intent`` as produced by the extended
                     conversational_gate; ``None`` when lane classification
                     did not run or failed.
        available_tools: The request-time ``state["tools"]`` array.
        short_circuit_count_this_turn: FR-010 doom-loop counter — on the
                                       second short-circuit in a turn we
                                       accept the agent's choice.
        short_circuit_confidence_floor: Minimum ``lane_confidence`` for
                                        a HYBRID short-circuit to fire.
    """
    # ── Rule 1: no classification ─────────────────────────────────────────
    if turn_intent is None:
        return VerifierDecision(action="pass", reason="no_classification")

    lane = turn_intent.get("lane", "UNDETERMINED")
    if lane == "UNDETERMINED":
        return VerifierDecision(action="pass", reason="no_classification")

    pending = _derive_pending_paradigms(pending_calls)
    required = _LANE_TO_REQUIRED_PARADIGMS.get(lane, frozenset())
    available = _derive_available_paradigms(available_tools)
    lane_confidence = float(turn_intent.get("lane_confidence", 0.0) or 0.0)

    # Compute helper flags used by multiple rules below.
    hybrid_partial = (
        lane == "HYBRID"
        and pending
        and pending.issubset({"INTERNAL_KB", "WEB"})
        and pending != {"INTERNAL_KB", "WEB"}
    )
    llm_only_violated = lane == "LLM_ONLY" and bool(pending)
    internal_web_only = lane == "INTERNAL" and pending == {"WEB"}
    external_with_internal = lane == "EXTERNAL" and "INTERNAL_KB" in pending

    # ── Rule 2: low confidence on HYBRID mismatch → advisory ──────────────
    if hybrid_partial and lane_confidence < short_circuit_confidence_floor:
        return VerifierDecision(
            action="advisory",
            reason="advisory_low_confidence_hybrid",
            pending_paradigms=pending,
            required_paradigms=required,
            available_paradigms=available,
        )

    # ── Rule 3: required paradigm not bound → advisory_downgraded ─────────
    # Fires whenever the declared lane needs a paradigm the tenant has
    # not bound in this turn. Overrides HYBRID short-circuit because we
    # can't demand what isn't available.
    if required and not required.issubset(available):
        missing = required - available
        missing_tag = "_".join(sorted(p.lower() for p in missing))
        return VerifierDecision(
            action="advisory_downgraded",
            reason=f"downgraded_paradigm_not_bound_{missing_tag}",
            pending_paradigms=pending,
            required_paradigms=required,
            available_paradigms=available,
        )

    # ── Rule 4: doom-loop cap ─────────────────────────────────────────────
    # A HYBRID mismatch already fired a short-circuit on this turn; accept
    # the agent's choice on the second miss and let finalize mark it as
    # an unsuccessful recovery.
    if hybrid_partial and short_circuit_count_this_turn >= 1:
        return VerifierDecision(
            action="pass",
            reason="hybrid_loop_abandoned",
            pending_paradigms=pending,
            required_paradigms=required,
            available_paradigms=available,
        )

    # ── Rule 5: LLM_ONLY violated → advisory ──────────────────────────────
    if llm_only_violated:
        return VerifierDecision(
            action="advisory",
            reason="advisory_llm_only_violated",
            pending_paradigms=pending,
            required_paradigms=required,
            available_paradigms=available,
        )

    # ── Rule 6: HYBRID mismatch → short_circuit ───────────────────────────
    if hybrid_partial:
        missing = frozenset({"INTERNAL_KB", "WEB"}) - pending
        missing_tag = "_".join(sorted(p.lower() for p in missing))
        return VerifierDecision(
            action="short_circuit",
            reason=f"short_circuit_hybrid_missing_{missing_tag}",
            pending_paradigms=pending,
            required_paradigms=required,
            available_paradigms=available,
        )

    # ── Rule 7: INTERNAL served only by WEB → advisory ────────────────────
    if internal_web_only:
        return VerifierDecision(
            action="advisory",
            reason="advisory_internal_web_only",
            pending_paradigms=pending,
            required_paradigms=required,
            available_paradigms=available,
        )

    # ── Rule 8: EXTERNAL served with INTERNAL → advisory ──────────────────
    if external_with_internal:
        return VerifierDecision(
            action="advisory",
            reason="advisory_external_with_internal",
            pending_paradigms=pending,
            required_paradigms=required,
            available_paradigms=available,
        )

    # ── Rule 9: pass ──────────────────────────────────────────────────────
    return VerifierDecision(
        action="pass",
        reason="match",
        pending_paradigms=pending,
        required_paradigms=required,
        available_paradigms=available,
    )


# ---------------------------------------------------------------------------
# Spec 020 — verifier support helpers (T019 + T020)
# ---------------------------------------------------------------------------


_VERIFIER_MSG_NAME = "system_verifier"
_SHORT_CIRCUIT_MARKER = "[VERIFIER — correction required before execution]"
_ADVISORY_MARKER = "[VERIFIER — advisory]"
_DOWNGRADED_MARKER = "[VERIFIER — downgraded to advisory]"


def _count_short_circuits_this_turn(state: RetrievalState) -> int:
    """Count prior HYBRID short-circuit messages since the last HumanMessage.

    Short-circuit messages are emitted by this module with
    ``name=system_verifier`` and a known content marker. We scan
    backwards from the last message; a HumanMessage terminates the
    count so multi-turn conversations don't leak.
    """
    messages: list[BaseMessage] = state.get("messages", []) or []
    count = 0
    for msg in reversed(messages):
        if isinstance(msg, AIMessage):
            continue
        if msg.__class__.__name__ == "HumanMessage":
            break
        if isinstance(msg, SystemMessage):
            if getattr(msg, "name", None) == _VERIFIER_MSG_NAME and isinstance(msg.content, str):
                if msg.content.startswith(_SHORT_CIRCUIT_MARKER):
                    count += 1
    return count


def _build_verifier_message(
    decision: VerifierDecision, turn_intent: Mapping[str, Any] | None
) -> SystemMessage:
    """Render the SystemMessage for a non-pass verifier action.

    Templates match
    ``specs/020-tool-lane-selection/contracts/verifier-behaviour.md``
    §SystemMessage shapes. Wording is tunable during rollout (Phase 1b
    guided mode) without contract changes.
    """
    ti = turn_intent or {}
    lane = ti.get("lane", "UNDETERMINED")
    conf = float(ti.get("lane_confidence", 0.0) or 0.0)
    pending = sorted(decision.pending_paradigms)
    required = sorted(decision.required_paradigms)
    missing = sorted(decision.required_paradigms - decision.pending_paradigms)

    if decision.action == "short_circuit":
        missing_str = ", ".join(missing) or "the missing paradigm"
        present_str = ", ".join(pending) or "none"
        int_ev = ti.get("internal_entity_evidence", []) or []
        ext_ev = ti.get("external_signal_evidence", []) or []
        body = (
            f"{_SHORT_CIRCUIT_MARKER}\n\n"
            f"Declared lane: {lane} ({conf:.2f}).\n"
            f"You queued paradigms: {present_str}.\n"
            f"Missing: {missing_str}.\n\n"
            "HYBRID turns expect evidence from BOTH an internal KB tool AND a web "
            "tool in the same round, because the question names an internal entity "
            "and asks about outside-world facts about it.\n\n"
            f"You MUST include at least one {missing_str} tool in your next turn "
            "unless you can explicitly justify why the perspective is unnecessary "
            "for this specific query. If you skip, state the justification in your "
            "final answer.\n\n"
            "Evidence from the classifier:\n"
            f"- internal entities seen: {list(int_ev)}\n"
            f"- external signals seen: {list(ext_ev)}\n\n"
            "Your queued tools were NOT executed this round."
        )
    elif decision.action == "advisory_downgraded":
        required_str = ", ".join(required) or "a specific paradigm"
        missing_str = ", ".join(missing) or "one required paradigm"
        body = (
            f"{_DOWNGRADED_MARKER}\n\n"
            f"The turn-intent classifier labelled this turn {lane} "
            f"(confidence {conf:.2f}), which would normally require evidence from "
            f"{required_str}. However, {missing_str} tools are not bound in this "
            "request, so the required fan-out is not possible.\n\n"
            "Proceed with the tools you have. If your final answer would benefit "
            f"from {missing_str} evidence that you cannot produce, say so explicitly "
            "and label the gap rather than fabricating."
        )
    else:
        # advisory paths (rules 2, 5, 7, 8)
        mismatch_desc = {
            "advisory_llm_only_violated": (
                "contradicts LLM_ONLY — your queued tools suggest you are fetching new facts"
            ),
            "advisory_internal_web_only": (
                "served INTERNAL with web only — consider whether the internal KB "
                "has the answer you need"
            ),
            "advisory_external_with_internal": (
                "served EXTERNAL alongside an internal KB — the KB is unlikely to "
                "hold outside-world facts"
            ),
            "advisory_low_confidence_hybrid": (
                "the classifier's HYBRID verdict is low-confidence so enforcement "
                "is relaxed to advisory for this turn"
            ),
        }.get(
            decision.reason,
            "is not fully aligned with the declared lane",
        )
        pending_str = ", ".join(pending) or "none"
        body = (
            f"{_ADVISORY_MARKER}\n\n"
            f"The turn-intent classifier labelled this turn {lane} "
            f"(confidence {conf:.2f}).\n"
            f"Your queued tools span paradigms: {pending_str} — which {mismatch_desc}.\n\n"
            "You may proceed, OR adjust your tool selection if your own reading of "
            "the turn disagrees with the classifier. Include a one-sentence "
            "justification in your final answer if you override.\n\n"
            "This is an advisory; it does not block your next action."
        )

    return SystemMessage(content=body, name=_VERIFIER_MSG_NAME)


# ---------------------------------------------------------------------------
# ToolNode singleton
# ---------------------------------------------------------------------------

# Lazy singleton – created on first invocation (thread-safe)
_tool_node: ToolNode | None = None
_tool_node_lock = threading.Lock()


def _get_tool_node() -> ToolNode:
    """Get or create the ToolNode singleton with all registered tools."""
    global _tool_node
    if _tool_node is not None:
        return _tool_node
    with _tool_node_lock:
        if _tool_node is None:  # double-check after acquiring lock
            registry = get_tool_registry()
            all_tool_ids = registry.list_ids()
            all_tools = registry.get_tools(all_tool_ids)
            logger.info(
                "tool_node_created",
                tool_count=len(all_tools),
                tool_ids=all_tool_ids,
            )
            _tool_node = ToolNode(
                tools=all_tools,
                awrap_tool_call=agui_tool_wrapper,
                handle_tool_errors=True,
            )
    return _tool_node


def _find_context_item(
    state: RetrievalState,
    description: str,
) -> dict[str, Any] | None:
    """Find a specific context item from AG-UI context by description.

    Handles both Pydantic ``Context`` objects (as stored by the AG-UI
    library at runtime) and plain dicts (after checkpoint deserialization).
    ``Context.value`` is typed as ``str`` in the protocol, so dict payloads
    arrive as JSON strings and must be parsed.

    Args:
        state: Current graph state
        description: The ``description`` field to search for

    Returns:
        The parsed ``value`` dict of the matching context item, or None
    """
    for agui_key in ("ag-ui", "ag_ui"):
        agui_ns = state.get(agui_key, {})
        if not isinstance(agui_ns, dict):
            continue
        for item in agui_ns.get("context", []):
            # AG-UI stores Pydantic Context objects; checkpoints store dicts
            if isinstance(item, dict):
                desc = item.get("description")
                raw_value = item.get("value")
            elif hasattr(item, "description"):
                desc = getattr(item, "description", None)
                raw_value = getattr(item, "value", None)
            else:
                continue

            if desc != description:
                continue

            # Value is already a dict (e.g. from checkpoint deserialization)
            if isinstance(raw_value, dict):
                return raw_value
            # Value is a JSON string (AG-UI protocol: Context.value is str)
            if isinstance(raw_value, str):
                try:
                    parsed = json.loads(raw_value)
                    return parsed if isinstance(parsed, dict) else None
                except (json.JSONDecodeError, TypeError):
                    return None
    return None


def _extract_document_ids(raw: dict[str, Any] | None) -> list[str] | None:
    """Normalise a raw AG-UI context dict into a flat list of document IDs.

    Accepts ``{"document_ids": [...]}`` or ``{"document_id": "..."}``
    and always returns ``list[str] | None``.
    """
    if not raw:
        return None
    if ids := raw.get("document_ids"):
        return list(ids)
    if single := raw.get("document_id"):
        return [str(single)]
    return None


def _extract_pending_tool_calls(messages: list[BaseMessage]) -> list[dict[str, Any]]:
    """Extract tool calls from the last AIMessage.

    Args:
        messages: Current message list

    Returns:
        List of tool_call dicts from the last AIMessage
    """
    for msg in reversed(messages):
        if isinstance(msg, AIMessage) and hasattr(msg, "tool_calls") and msg.tool_calls:
            return [dict(tc) for tc in msg.tool_calls]
    return []


def _slash_command_for_skill(skill_id: str) -> str:
    """Return the slash command for ``skill_id`` (e.g.
    ``"powerpoint-deck"`` → ``"/create-deck"``) or ``""`` when the
    catalog has no slash registered. Used by the slash-only gate to
    name the right command in the refusal envelope so the agent tells
    the user which command to retype."""
    if not skill_id:
        return ""
    try:
        from ...core.thinky_actions_catalog import get_catalog

        catalog = get_catalog()
        for skill in catalog.all_skills():
            if skill.id == skill_id and skill.slash_command:
                return skill.slash_command
    except Exception:  # noqa: BLE001 — best-effort lookup, refusal envelope still works without it
        return ""
    return ""


def _identify_unauthorised_thinky_calls(
    *,
    pending_calls: list[dict[str, Any]],
    was_skill_dispatch: bool,
    iteration_eligible_skill_ids: set[str],
    skills_require_slash: bool,
    registry: Any | None = None,
) -> list[dict[str, Any]]:
    """Return the subset of ``pending_calls`` that are thinky-actions
    skills the agent is NOT authorised to dispatch this turn.

    The gate fires when:
      * ``skills_require_slash`` is True (feature flag), AND
      * ``was_skill_dispatch`` is False (no slash matched this turn), AND
      * the called skill is not in ``iteration_eligible_skill_ids``
        (no prior plan in this thread).

    Pure function — used both inline in ``tool_node_fn`` and from
    unit tests. Returns an empty list when the gate doesn't fire OR
    no thinky tools are in the batch."""
    if not skills_require_slash or was_skill_dispatch or not pending_calls:
        return []
    reg = registry if registry is not None else get_tool_registry()
    from ...tools.registry.models import ToolCategory

    blocked: list[dict[str, Any]] = []
    for tc in pending_calls:
        tool_name = tc.get("name", "")
        registered = reg.get(tool_name)
        if registered is None:
            continue
        if registered.metadata.category != ToolCategory.THINKY_ACTIONS:
            continue
        if tool_name in iteration_eligible_skill_ids:
            continue
        blocked.append(tc)
    return blocked


def _build_skill_requires_slash_message(tool_call: dict[str, Any]) -> ToolMessage:
    """Build a ToolMessage carrying the ``skill_requires_slash`` failure
    envelope for one blocked thinky tool call. The agent's
    ``skill_artifact_handling`` block surfaces ``error.message`` to
    the user — which names the right slash to retype."""
    tool_name = tool_call.get("name", "")
    slash = _slash_command_for_skill(tool_name)
    slash_hint = f"`{slash}`" if slash else "the matching slash command"
    payload = {
        "status": "failure",
        "skill": tool_name,
        "error": {
            "code": "skill_requires_slash",
            "message": (
                f"The `{tool_name}` skill is dispatched only when the "
                f"user explicitly types {slash_hint} (or asks to update "
                f"a previously-generated artifact in this thread). Tell "
                f"the user to retry their request prefixed with "
                f"{slash_hint} followed by their brief."
            ),
            "status_code": 403,
        },
        "source": "thinky-actions",
    }
    return ToolMessage(
        content=json.dumps(payload),
        tool_call_id=tool_call.get("id") or tool_call.get("tool_call_id") or "",
        name=tool_name,
    )


def _identify_redundant_clarification_calls(
    *,
    pending_calls: list[dict[str, Any]],
    messages: list[Any],
) -> list[dict[str, Any]]:
    """Block agent ``request_clarification`` when a skill in this turn
    already emitted ``needs_clarification`` (FE rendered the card).
    Real (un-named) HumanMessage marks the turn boundary; system-
    injected ones (reflect, distillation) carry ``name`` and don't.
    """
    if not pending_calls:
        return []
    current_turn_has_clarification = False
    for msg in reversed(messages):
        if isinstance(msg, HumanMessage) and not getattr(msg, "name", None):
            break
        if isinstance(msg, ToolMessage):
            content = msg.content if isinstance(msg.content, str) else str(msg.content)
            if _extract_clarification(content) is not None:
                current_turn_has_clarification = True
                break
    if not current_turn_has_clarification:
        return []
    return [tc for tc in pending_calls if tc.get("name") == "request_clarification"]


def _build_redundant_clarification_skip_message(tool_call: dict[str, Any]) -> ToolMessage:
    """ToolMessage telling the agent its redundant request_clarification
    was skipped (skill already showed the card). status=skipped so the
    agent treats it as productive and doesn't retry."""
    payload = {
        "status": "skipped",
        "tool": "request_clarification",
        "reason": (
            "redundant_after_needs_clarification: the prior skill tool "
            "already emitted a clarification card via "
            "tool_output_metas[].clarification — the FE has rendered "
            "the rationale + clickable suggestions. Do not re-invoke "
            "request_clarification. Just narrate briefly (one short "
            "sentence acknowledging the choice the user has to make)."
        ),
    }
    return ToolMessage(
        content=json.dumps(payload),
        tool_call_id=tool_call.get("id") or tool_call.get("tool_call_id") or "",
        name="request_clarification",
    )


def _batch_contains_thinky_tool(
    pending_calls: list[dict[str, Any]],
    registry: Any = None,
) -> bool:
    """Return True when any tool_call in the batch maps to a Thinky skill.

    Used by ``tool_node_fn`` to flag case-3 skill dispatches — the
    agent picked a Thinky Actions skill via native tool-calling — so
    finalize / online-eval / cross-session memory can gate on the same
    ``was_skill_dispatch`` signal that ``slash_dispatch_node`` sets on
    case-2 turns. See the comment block in ``tool_node_fn`` for why
    mixed batches still flip the flag.

    Args:
        pending_calls: Tool-call dicts extracted from the invoking AIMessage.
        registry: Optional registry override for tests; falls back to the
            process-level ``get_tool_registry()`` singleton.
    """
    if not pending_calls:
        return False
    reg = registry if registry is not None else get_tool_registry()
    for tc in pending_calls:
        registered = reg.get(tc.get("name", ""))
        if registered and registered.metadata.source == "thinky_actions":
            return True
    return False


# Source-identifier fields checked in order when computing a sources digest.
# First match per-item wins. Covers the three main retrieval shapes:
#   * Weaviate / Neo4j (``chunk_id`` / ``id``)
#   * Personal-mini-rag (``document_id`` / ``source``)
#   * Web (Tavily / emagine_web_search) — fall back to ``url`` / ``title``
_SOURCE_ID_FIELDS = (
    "chunk_id",
    "id",
    "document_id",
    "uri",
    "url",
    "source",
    "title",
)


def _extract_quality_from_content(
    content: str,
) -> tuple[int, bool, bool, float, str, list[str]]:
    """Infer result quality from tool content in a deterministic way.

    Returns:
        ``(result_count, is_empty, has_errors, max_relevance_score,
          error_detail, source_ids)``. ``source_ids`` is a best-effort list
        of stable identifiers (first hit among ``_SOURCE_ID_FIELDS``) per
        item and is fed into :func:`_sources_digest` upstream to let reflect
        spot an identical re-run (see 018 §5.6). Empty for opaque or non-
        JSON payloads — that turn simply won't match a future re-run,
        which is the safe default.
    """
    text = content.strip()
    if not text:
        return 0, True, False, 0.0, "", []

    if text.lower().startswith("error:"):
        return 0, False, True, 0.0, text[:400], []

    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        # Non-JSON payloads are treated as successful opaque content.
        return 1, False, False, 0.0, "", []

    items: list[dict[str, Any]] = []
    if isinstance(data, list):
        items = [x for x in data if isinstance(x, dict)]
    elif isinstance(data, dict):
        if isinstance(data.get("results"), list):
            items = [x for x in data["results"] if isinstance(x, dict)]
        elif isinstance(data.get("data"), list):
            items = [x for x in data["data"] if isinstance(x, dict)]
        elif data.get("error"):
            return 0, False, True, 0.0, str(data.get("error"))[:400], []
    else:
        return 1, False, False, 0.0, "", []

    count = len(items)
    if count == 0:
        detail = ""
        if isinstance(data, dict):
            msg = data.get("message")
            if isinstance(msg, str):
                detail = msg[:400]
        return 0, True, False, 0.0, detail, []

    max_score = 0.0
    source_ids: list[str] = []
    for item in items:
        for key in ("score", "relevance_score"):
            val = item.get(key)
            if isinstance(val, int | float):
                max_score = max(max_score, float(val))
        # Best-effort source identity capture. We look at a fixed priority
        # list so the digest is stable across runs (identical result →
        # identical digest).
        for key in _SOURCE_ID_FIELDS:
            val = item.get(key)
            if isinstance(val, str) and val:
                source_ids.append(val.strip())
                break

    return count, False, False, max_score, "", source_ids


def _sources_digest(source_ids: list[str]) -> str:
    """Return a stable 12-char digest for a list of source identifiers.

    Order-independent (so re-ranked identical sources are still flagged as
    "same"), collision-resistant enough for the reflect-time dedupe check,
    and intentionally short so it's cheap to keep in state and surface in
    the reflect prompt. Empty string when ``source_ids`` is empty.
    """
    if not source_ids:
        return ""
    joined = "|".join(sorted({s for s in source_ids if s}))
    if not joined:
        return ""
    return hashlib.sha1(joined.encode("utf-8")).hexdigest()[:12]  # noqa: S324 — non-cryptographic fingerprint


_QUERY_ARG_KEYS = ("query", "q", "question", "search_query", "cypher", "sql")


def _extract_call_query(call: dict[str, Any]) -> str:
    """Extract a human-readable query string from a tool call's args.

    Walks a priority list of arg keys (``query``, ``q``, ``question`` …) so
    tools that name their primary text input differently still end up with
    something useful in ``tool_sequence`` (see 018 §5.3). Returns an empty
    string when no matching string-typed arg is present.
    """
    args = call.get("args") or {}
    if not isinstance(args, dict):
        return ""
    for key in _QUERY_ARG_KEYS:
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _extract_plan_handles(
    content: str,
) -> tuple[str, dict[str, Any] | None, str] | None:
    """Pull plan_id / plan_summary / plan_url from a Thinky envelope.
    None for non-skill tools, legacy llm_loop skills, or unparseable
    payloads — no handles to forward in those cases.
    """
    text = (content or "").strip()
    if not text or not text.startswith("{"):
        return None
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    artifact = data.get("artifact")
    if not isinstance(artifact, dict):
        return None
    plan_id = artifact.get("plan_id") or ""
    plan_url = artifact.get("plan_url") or ""
    plan_summary = artifact.get("plan_summary")
    if not isinstance(plan_summary, dict):
        plan_summary = None
    if not plan_id and plan_summary is None and not plan_url:
        return None
    return str(plan_id), plan_summary, str(plan_url)


def _extract_clarification(content: str) -> dict[str, Any] | None:
    """Pull the clarification payload from a needs_clarification
    envelope. None for every other status — FE only renders the card
    when one is explicitly surfaced; agent skips its follow-up call.
    """
    text = (content or "").strip()
    if not text or not text.startswith("{"):
        return None
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("status") != "needs_clarification":
        return None
    clarification = data.get("clarification")
    if not isinstance(clarification, dict) or not clarification:
        return None
    return clarification


def _build_tool_output_metas(
    *,
    pending_calls: list[dict[str, Any]],
    result_messages: list[Any],
    elapsed_ms: int,
) -> list[dict[str, Any]]:
    """Build normalized ToolOutputMeta entries for this tool batch.

    Each entry captures both the *input* (tool name + best-effort query
    text) and the *output* (result count, status, error detail, and a short
    deterministic ``sources_digest``). Because ``tool_output_metas`` is
    append-only in state, ``finalize`` can derive ``tool_sequence`` /
    ``search_queries`` from these entries even when later nodes (reflect,
    re-runs) mutate ``AIMessage.tool_calls``. See 018 §5.3.
    """
    registry = get_tool_registry()
    by_name: dict[str, list[ToolMessage]] = {}
    for msg in result_messages:
        if isinstance(msg, ToolMessage):
            name = getattr(msg, "name", "") or ""
            by_name.setdefault(name, []).append(msg)

    per_tool_latency = max(1, round(elapsed_ms / max(1, len(pending_calls))))
    metas: list[dict[str, Any]] = []
    for call in pending_calls:
        tool_name = str(call.get("name", ""))
        call_query = _extract_call_query(call)
        messages_for_tool = by_name.get(tool_name, [])
        result_count = 0
        is_empty = True
        has_errors = False
        max_score = 0.0
        error_detail = ""
        collected_source_ids: list[str] = []

        # Hoist plan handles from skill envelope onto the meta — drives
        # finalize cross-session memory writes + FE plan summary render.
        # Empty / None for non-skill tools and legacy llm_loop skills.
        plan_id = ""
        plan_summary: dict[str, Any] | None = None
        plan_url = ""
        clarification: dict[str, Any] | None = None

        if messages_for_tool:
            # Aggregate across all ToolMessages for this tool in the same batch.
            aggregate_empty = True
            for tmsg in messages_for_tool:
                content = tmsg.content if isinstance(tmsg.content, str) else str(tmsg.content)
                count, empty, errored, score, detail, ids = _extract_quality_from_content(content)
                result_count += count
                aggregate_empty = aggregate_empty and empty
                has_errors = has_errors or errored
                max_score = max(max_score, score)
                if detail and not error_detail:
                    error_detail = detail
                if ids:
                    collected_source_ids.extend(ids)
                # Pull plan handles out of the JSON envelope when present.
                # First successful extraction wins — multi-message batches
                # for the same tool name don't happen for skill calls
                # today, but if they do, we keep the earliest plan_id.
                if not plan_id:
                    extracted = _extract_plan_handles(content)
                    if extracted is not None:
                        plan_id, plan_summary, plan_url = extracted
                # First-wins clarification payload — surfaced on the meta
                # so the FE renders the suggestion card.
                if clarification is None:
                    clarification = _extract_clarification(content)
            is_empty = aggregate_empty and not has_errors
        else:
            has_errors = True
            is_empty = False
            error_detail = "No ToolMessage returned for pending tool call"

        # needs_clarification is a successful "needs input" envelope,
        # not an error — override so the FE doesn't render a red tile
        # alongside the clarification card.
        if clarification is not None:
            has_errors = False
            is_empty = False
            error_detail = ""

        status = "error" if has_errors else ("empty" if is_empty else "success")
        if clarification is not None:
            status = "needs_clarification"
        registered = registry.get(tool_name)
        fallback_tools = registered.metadata.fallback_tools if registered else []
        meta = ToolOutputMeta(
            tool_id=tool_name,
            status=status,
            result_count=result_count,
            is_empty=is_empty,
            has_errors=has_errors,
            latency_ms=per_tool_latency,
            max_relevance_score=max_score,
            error_detail=error_detail,
            fallback_tools=fallback_tools,
            query=call_query,
            sources_digest=_sources_digest(collected_source_ids),
            plan_id=plan_id,
            plan_summary=plan_summary,
            plan_url=plan_url,
            clarification=clarification,
        )
        metas.append(meta.to_dict())

    return metas


async def tool_node_fn(state: RetrievalState) -> dict[str, Any]:
    """Set ContextVars from state, then delegate to ToolNode.

    This wrapper runs *before* every tool execution batch so that
    tools can read request-scoped data via ``get_current_user_id()``
    and ``get_personal_rag_doc_ids()`` without needing the graph state.

    Args:
        state: Current graph state (contains user_context and ag_ui)

    Returns:
        State update from ToolNode (messages with ToolMessages)
    """
    # Pin the LangGraph node span up-front so error-reason attributes
    # emitted after the tool batch completes don't land on the outer
    # HTTP span under the OpenInference instrumentor.
    node_span = capture_current_span()
    # 1. Set user_id ContextVar from state
    #    user_context is populated by get_stream_kwargs from forwarded_props
    user_ctx = state.get("user_context", {})
    uid = user_ctx.get("user_id", "") if isinstance(user_ctx, dict) else ""
    set_current_user_id(uid)

    # 2. Normalise AG-UI context into a typed list[str] of document IDs.
    doc_filter = _find_context_item(state, "personal_rag_filter")
    doc_ids = _extract_document_ids(doc_filter)
    set_personal_rag_doc_ids(doc_ids)

    logger.debug(
        "tool_node_context_set",
        user_id=uid[:16] if uid else "",
        doc_ids_count=len(doc_ids) if doc_ids else 0,
    )

    # 3. Log which tools are about to be executed (batch-level)
    messages = state.get("messages", [])
    # Stash the in-turn message stack for tools that need prior context
    # (Thinky Actions skills thread ``conversation_history`` through to
    # ``/execute_lra`` so multi-turn refinement produces coherent
    # artefacts — FR-008). Retrieval tools ignore it; the ContextVar is
    # cheap and never raises if unused.
    set_current_turn_messages(messages)
    # Mirror the slash-dispatch flag into a ContextVar so the
    # thinky-actions tool wrapper can enforce the structural rule
    # "fresh dispatch requires slash this turn" without re-reading
    # state from inside its closure (the wrapper runs under
    # LangGraph's ToolNode which doesn't pass state through).
    set_was_skill_dispatch(bool(state.get("was_skill_dispatch", False)))
    pending_calls = _extract_pending_tool_calls(messages)
    if pending_calls:
        tool_names = [tc.get("name", "?") for tc in pending_calls]
        logger.info(
            "tool_batch_start",
            batch_size=len(pending_calls),
            tools=tool_names,
            parallel=len(pending_calls) > 1,
        )

    # Case-3 companion to ``slash_dispatch_node``'s flag: when the agent
    # itself reached for a Thinky Actions skill via native tool-calling,
    # the turn's primary output is an artifact envelope (or a timeout
    # failure) — not a grounded textual answer. Finalize / online-eval /
    # cross-session memory should skip scoring and extraction on these
    # turns for the same reasons they skip slash-dispatched ones:
    # judge grounding is meaningless on narration-of-an-artifact, eval
    # metrics become noisy, and preference extraction shouldn't absorb
    # phrasing from a one-shot skill brief.
    has_thinky_in_batch = _batch_contains_thinky_tool(pending_calls)
    if has_thinky_in_batch:
        logger.info(
            "thinky_actions_in_tool_batch",
            tools=[tc.get("name", "?") for tc in pending_calls],
            reason="agent_picked_thinky_skill_case_3",
        )

    # 3a. Slash-only gate (defence in depth — ``agent_node`` already
    # filters the bind list, but a stale tool_call from a prior turn
    # or an LLM that hallucinates a tool name not in its catalog would
    # still produce a thinky call here). Refuses unauthorised thinky
    # calls with a structured ``skill_requires_slash`` failure so the
    # agent's next turn can tell the user which slash to type.
    from ...core.config import get_thinky_actions_config

    thinky_cfg = get_thinky_actions_config()
    blocked_tool_calls = _identify_unauthorised_thinky_calls(
        pending_calls=pending_calls,
        was_skill_dispatch=state.get("was_skill_dispatch", False),
        iteration_eligible_skill_ids=set(state.get("iteration_eligible_skill_ids") or []),
        skills_require_slash=thinky_cfg.skills_require_slash,
    )

    if blocked_tool_calls:
        blocked_messages: list[BaseMessage] = [
            _build_skill_requires_slash_message(tc) for tc in blocked_tool_calls
        ]
        logger.warning(
            "skill_dispatch_refused_no_slash",
            blocked_tools=[tc.get("name", "") for tc in blocked_tool_calls],
            iteration_eligible=sorted(state.get("iteration_eligible_skill_ids") or []),
        )
        return {
            "messages": blocked_messages,
            "execution_meta": {"slash_only_gate_action": "blocked"},
        }

    # 3a-bis. Skip a redundant agent ``request_clarification`` when the
    # current turn already shipped a needs_clarification envelope from
    # a skill — structural guard against the prompt-rule failing.
    redundant_clar_calls = _identify_redundant_clarification_calls(
        pending_calls=pending_calls, messages=messages
    )
    if redundant_clar_calls:
        redundant_messages: list[BaseMessage] = [
            _build_redundant_clarification_skip_message(tc) for tc in redundant_clar_calls
        ]
        logger.info(
            "request_clarification_redundant_skipped",
            blocked_tools=[tc.get("name", "") for tc in redundant_clar_calls],
            reason="prior_tool_already_emitted_needs_clarification",
        )
        return {
            "messages": redundant_messages,
            "execution_meta": {"clarification_dedup_action": "skipped"},
        }

    # 3b. Spec 020 — lane alignment verifier (T018-T023). Fires only when
    # the operational flag is ``guided`` or ``enforced``; ``shadow`` mode
    # records observability but does not emit a SystemMessage; ``disabled``
    # skips entirely.
    from ...core.config import get_graph_config

    turn_cfg = get_graph_config().turn_intent
    flag_state = turn_cfg.flag_state
    sc_count = _count_short_circuits_this_turn(state) if pending_calls else 0
    verifier_decision = _verify_lane_alignment(
        pending_calls=pending_calls,
        turn_intent=state.get("turn_intent"),
        available_tools=state.get("tools", []),
        short_circuit_count_this_turn=sc_count,
        short_circuit_confidence_floor=turn_cfg.short_circuit_confidence_floor,
    )

    # Guided mode downgrades short_circuit to advisory-logged but does NOT
    # skip execution. Enforced mode honours short_circuit for real.
    enforce_short_circuit = flag_state == "enforced" and verifier_decision.action == "short_circuit"
    emit_system_message = flag_state in ("guided", "enforced") and verifier_decision.action in (
        "advisory",
        "advisory_downgraded",
        "short_circuit",
    )

    verifier_action_attr: str
    if verifier_decision.action == "pass":
        verifier_action_attr = f"pass_{verifier_decision.reason}"
    elif verifier_decision.action == "short_circuit" and not enforce_short_circuit:
        # Guided mode: record the would-have-fired action without acting.
        verifier_action_attr = (
            f"would_short_circuit_{verifier_decision.reason.removeprefix('short_circuit_')}"
        )
    else:
        verifier_action_attr = verifier_decision.reason

    if pending_calls:
        add_node_attributes(
            "tool",
            span=node_span,
            **{
                "turn.lane_verifier_action": verifier_action_attr,
                "turn.lane_verifier_pending": ",".join(sorted(verifier_decision.pending_paradigms)),
                "turn.lane_verifier_required": ",".join(
                    sorted(verifier_decision.required_paradigms)
                ),
                "turn.lane_verifier_short_circuit_count": sc_count,
            },
        )

    # Handle the doom-loop abandon path (rule 4) — record the flag even
    # though we pass through, so finalize can surface it on the turn span.
    hybrid_recovery_failed = verifier_decision.reason == "hybrid_loop_abandoned"
    if hybrid_recovery_failed:
        logger.warning(
            "tool_lane_hybrid_loop_abandoned",
            lane_confidence=(state.get("turn_intent") or {}).get("lane_confidence"),
            pending_paradigms=sorted(verifier_decision.pending_paradigms),
            internal_entity_evidence=(state.get("turn_intent") or {}).get(
                "internal_entity_evidence", []
            ),
            external_signal_evidence=(state.get("turn_intent") or {}).get(
                "external_signal_evidence", []
            ),
        )

    # T021 — short_circuit path: skip execution, return the correction
    # reflect message and let the agent retry. Uses one tool round from
    # the existing budget.
    if enforce_short_circuit:
        verifier_msg = _build_verifier_message(verifier_decision, state.get("turn_intent"))
        return {
            "messages": [verifier_msg],
            "execution_meta": {
                "lane_verifier_action": verifier_action_attr,
            },
        }

    # T022 — advisory / advisory_downgraded path: inject the reflect
    # message AFTER tool execution so the agent reads it alongside the
    # real tool results. We stash the SystemMessage to append to the
    # result later, rather than prepending before execution.
    pending_advisory_message: SystemMessage | None = None
    if emit_system_message and verifier_decision.action != "short_circuit":
        pending_advisory_message = _build_verifier_message(
            verifier_decision, state.get("turn_intent")
        )

    # 4. Execute with timing (+ Spec 022 cost collection via contextvar)
    from ..cost_tracking import start_tool_cost_collection, stop_tool_cost_collection

    start_tool_cost_collection()
    start_time = time.monotonic()
    tool_node = _get_tool_node()
    result = await tool_node.ainvoke(state)
    elapsed_ms = round((time.monotonic() - start_time) * 1000)
    tool_cost_entries = stop_tool_cost_collection()

    # 5. Cap oversized results to prevent context flooding
    result = _cap_tool_results(result)

    # 6. Build normalized quality metadata for downstream nodes
    result_messages = result.get("messages", []) if isinstance(result, dict) else []
    tool_output_metas = _build_tool_output_metas(
        pending_calls=pending_calls,
        result_messages=result_messages,
        elapsed_ms=elapsed_ms,
    )

    # 6b. Record error reasons as span attributes for KPI dashboards
    for meta in tool_output_metas:
        if meta["status"] == "error" and meta.get("error_detail"):
            add_node_attributes(
                "tool",
                span=node_span,
                **{
                    f"tool.{meta['tool_id']}.error_reason": meta["error_detail"],
                },
            )

    fallback_advice: list[str] = []
    non_recoverable_markers = (
        "outside the supported first-merge sql retrieval surface",
        "expects a natural-language question",
    )
    for meta in tool_output_metas:
        if meta["status"] not in ("empty", "error"):
            continue
        if not meta.get("fallback_tools"):
            continue
        detail = str(meta.get("error_detail", "")).lower()
        if any(marker in detail for marker in non_recoverable_markers):
            continue
        fallback_advice.append(
            f"{meta['tool_id']} returned {meta['status']}; consider fallback tools: "
            f"{', '.join(meta['fallback_tools'])}"
        )

    # 7. Log batch completion
    logger.info(
        "tool_batch_complete",
        batch_size=len(pending_calls),
        results_returned=len(result_messages),
        total_elapsed_ms=elapsed_ms,
        tool_output_metas=tool_output_metas,
    )

    # 8. Increment tool_rounds counter and accumulate tool latency
    if isinstance(result, dict):
        result["tool_rounds"] = 1
        result["_tool_latency_ms"] = elapsed_ms
        result["tool_output_metas"] = tool_output_metas
        if tool_cost_entries:
            result["_cost_entries"] = tool_cost_entries
        # Surface the case-3 skill-dispatch signal detected pre-execution
        # (see comment above ``has_thinky_in_batch``). The reducer takes
        # last-write-wins, and slash_dispatch_node flipped this earlier
        # in case-2 turns; flipping it here on case-3 turns unifies the
        # downstream finalize / online-eval / memory gating.
        if has_thinky_in_batch:
            result["was_skill_dispatch"] = True

        # Build the outgoing messages list: tool results, then any
        # pre-existing recovery hint, then the verifier advisory (spec 020).
        outgoing_messages: list[BaseMessage] = list(result_messages)
        if fallback_advice:
            outgoing_messages.append(
                SystemMessage(
                    content=(
                        "[TOOL_RECOVERY_HINT]\n"
                        + "\n".join(f"- {line}" for line in fallback_advice)
                    ),
                    name="system_tool_recovery",
                ),
            )
        if pending_advisory_message is not None:
            outgoing_messages.append(pending_advisory_message)

        if outgoing_messages is not result_messages:
            result["messages"] = outgoing_messages

        # Carry lane-verifier signals into execution_meta so finalize
        # surfaces them on the turn span (T023 + T041).
        exec_update: dict[str, Any] = result.get("execution_meta", {}) or {}
        if verifier_action_attr:
            exec_update["lane_verifier_action"] = verifier_action_attr
        if hybrid_recovery_failed:
            exec_update["hybrid_recovery_failed"] = True
        if exec_update:
            result["execution_meta"] = exec_update

    return result


def reset_tool_node() -> None:
    """Reset the lazy singleton (for testing)."""
    global _tool_node
    _tool_node = None
