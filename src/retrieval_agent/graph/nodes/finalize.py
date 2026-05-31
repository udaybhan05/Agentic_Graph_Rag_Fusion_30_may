"""Finalize node — observability metadata + parallel judge.

Aggregates token usage, timing, intent, and confidence/grounding signals
from the graph state into a single ``ExecutionMeta`` object. Signals are
derived in layered priority order:

- Timing / tokens / tool rounds: scanned deterministically from the message stream.
- Confidence / grounding / reasoning: the **parallel adaptive judge** (see
  :mod:`retrieval_agent.graph.nodes.judge`) is the primary source of truth.
  A deterministic fallback fires when the judge is disabled, skipped
  (conversational turns, empty answer, zero tool rounds), times out, or raises.
- ``<agent_metadata>`` legacy tag: kept purely as a **checkpoint-replay
  safety net**. Old checkpoints created before the parallel-judge
  rollout may still carry the tag in the stored AIMessage content;
  parsing it lets those replays still populate sensible confidence
  values. The current agent prompt does NOT emit the tag.
- Intent: derived from the tool categories actually invoked.

Writes KPI values as filterable Phoenix span attributes on the **finalize
node span** (pinned at entry via :func:`capture_current_span`, since the
judge await can outlive the OpenInference node-span boundary) and stores
the meta in state so the final STATE_SNAPSHOT includes it via
``PublicState``.
"""

import asyncio
import json
import re
import time
from datetime import UTC
from typing import Any

import structlog
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.runnables import RunnableConfig

from ...core.config import (
    get_followups_config,
    get_generation_config,
    get_graph_config,
    get_judge_config,
)
from ...core.messages import coerce_message_text, slice_current_turn_messages
from ...observability.attributes import (
    add_node_attributes,
    capture_current_span,
    compute_hash,
)
from ...tools import ToolCategory, get_tool_registry
from ..cost_tracking import classify_cost_tier
from ..cross_session_memory import (
    extract_preference_signals,
    infer_profile_updates,
    resolve_runtime_store,
    write_user_memory,
)
from ..state import (
    CONFIDENCE_LEVELS,
    GROUNDING_LEVELS,
    ExecutionMeta,
    RetrievalState,
)

logger = structlog.get_logger()


# ---------------------------------------------------------------------------
# <agent_metadata> self-report envelope parser.
#
# The agent's ``<final_answer_format>`` prompt block asks the LLM to emit a
# short ``<agent_metadata>`` trailer on its final (no-tool-call) answer with
# ``confidence`` / ``grounding`` / ``reasoning`` fields. The tag is kept as
# a cheap self-report / replay-compatibility signal, even though the
# parallel judge is now the primary source of truth — some upstream models
# occasionally omit the judge (timeouts, degraded providers), and old
# checkpoints created before the judge rolled out still carry the tag.
#
# The tag is stripped from the user-facing stream by
# :class:`retrieval_agent.api.routes.copilot.AgentMetadataStripper` and from
# the synchronous ``/api/internal/query`` answer by
# :func:`strip_agent_metadata_text`, so the envelope never reaches the UI.
# Finalize parses it here, the parallel judge independently scores the same
# answer, and ``_compute_confidence_fields`` reconciles both with the
# deterministic fallback. Missing tags still yield ``(None, None, "")``, so
# the pipeline degrades cleanly if a model skips the envelope.
# ---------------------------------------------------------------------------

#: Tight budget for the post-timeout judge retry against ``fallback_model``.
#: Flash/Haiku land in 3-6s on the same prompt; 8s gives one retry's worth of
#: headroom without doubling the worst-case wall clock.
_JUDGE_TIMEOUT_FALLBACK_S = 8.0

#: Parse the structured <agent_metadata> tag.  Case-insensitive; dot matches
#: newlines so the block can span multiple lines.  ``[^<]+`` captures the
#: inner literal (no nested tags permitted) and later ``.strip().lower()``
#: normalises casing and stray whitespace emitted by Claude.  Missing tags
#: (e.g. a model that skipped the envelope) yield ``(None, None, "")``,
#: which the caller treats as "no self-report" and moves on to the judge /
#: deterministic fallback.
_AGENT_METADATA_PATTERN = re.compile(
    r"<agent_metadata>\s*"
    r"<confidence>(?P<confidence>[^<]+)</confidence>\s*"
    r"<grounding>(?P<grounding>[^<]+)</grounding>\s*"
    r"<reasoning>(?P<reasoning>[^<]*)</reasoning>\s*"
    r"</agent_metadata>",
    re.DOTALL | re.IGNORECASE,
)

_MAX_REASONING_CHARS = 200


def parse_agent_metadata(
    content: Any,
) -> tuple[str | None, str | None, str]:
    """Parse the ``<agent_metadata>`` tag from an AIMessage content.

    Accepts either a plain string or a list of LangChain content blocks
    (Anthropic Claude with extended thinking returns the latter). The
    payload is flattened via :func:`coerce_message_text` before parsing
    so the tag is found whether it lives in a ``str`` or a ``text`` block.

    Returns:
        A tuple ``(confidence, grounding, reasoning)``:
        - confidence: one of ``CONFIDENCE_LEVELS`` or ``None`` if absent/invalid.
        - grounding: one of ``GROUNDING_LEVELS`` or ``None`` if absent/invalid.
        - reasoning: free-text (truncated to ``_MAX_REASONING_CHARS``) or "".
    """
    content = coerce_message_text(content)
    if not content or "<agent_metadata>" not in content.lower():
        return (None, None, "")

    match = _AGENT_METADATA_PATTERN.search(content)
    if not match:
        logger.debug("finalize_metadata_malformed", content_preview=content[-400:])
        return (None, None, "")

    conf_raw = match.group("confidence").strip().lower()
    grounding_raw = match.group("grounding").strip().lower()
    reasoning_raw = match.group("reasoning").strip()

    confidence = conf_raw if conf_raw in CONFIDENCE_LEVELS else None
    grounding = grounding_raw if grounding_raw in GROUNDING_LEVELS else None
    reasoning = reasoning_raw[:_MAX_REASONING_CHARS]

    return (confidence, grounding, reasoning)


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------


def _aggregate_thinky_usage(messages: list[BaseMessage]) -> tuple[float, int, int]:
    """Sum ``total_cost_usd``, iterations, and reasoning_tokens from Thinky ToolMessages."""
    total_cost = 0.0
    iterations = 0
    reasoning = 0
    for msg in messages:
        if not isinstance(msg, ToolMessage):
            continue
        content = msg.content if isinstance(msg.content, str) else ""
        if not content or '"source":"thinky_actions"' not in content.replace(" ", ""):
            continue
        try:
            payload = json.loads(content)
        except (ValueError, TypeError):
            continue
        usage = payload.get("usage") if isinstance(payload, dict) else None
        if not isinstance(usage, dict):
            continue
        total_cost += float(usage.get("total_cost_usd") or 0.0)
        iterations += int(usage.get("iterations") or 0)
        reasoning += int(usage.get("reasoning_tokens") or 0)
    return total_cost, iterations, reasoning


def _count_sources(messages: list[BaseMessage]) -> int:
    """Count ToolMessages that represent external retrieval sources.

    Non-retrieval tools (UI / internal-reasoning payloads such as
    ``analyze_and_plan`` and ``request_clarification``) are excluded so
    they don't mask the ``source_count == 0`` fallback-confidence branch.
    Caller must pre-slice to the current turn.
    """
    # Lazy import — retrieval_graph transitively imports finalize.
    from ..retrieval_graph import _NON_RETRIEVAL_TOOLS

    return sum(
        1
        for m in messages
        if isinstance(m, ToolMessage)
        and (getattr(m, "name", None) or "") not in _NON_RETRIEVAL_TOOLS
    )


def _turn_has_clarification_call(turn_messages: list[BaseMessage]) -> bool:
    """Return True when ``request_clarification`` was called this turn.

    Used to skip the follow-ups generator on clarification turns — the
    turn is blocked on user input and the FE is about to render a
    clarification card, so chips would race it and produce an awkward
    "pick an option OR pick a drill-down" UI.
    """
    for msg in turn_messages:
        if not isinstance(msg, AIMessage):
            continue
        tool_calls = getattr(msg, "tool_calls", None) or []
        for call in tool_calls:
            if call.get("name") == "request_clarification":
                return True
    return False


def _count_turn_tool_rounds(turn_messages: list[BaseMessage]) -> int:
    """Count tool rounds initiated in the current turn.

    A "tool round" is one invocation of the tool node, which is driven
    by a single :class:`AIMessage` carrying at least one tool call. We
    count those AIMessages directly so the number matches the judge's
    gating semantics on a per-turn basis, regardless of how much history
    the thread-level ``tool_rounds`` reducer has accumulated.
    """
    return sum(
        1 for m in turn_messages if isinstance(m, AIMessage) and getattr(m, "tool_calls", None)
    )


def _slice_current_turn_tool_metas(
    turn_messages: list[BaseMessage],
    all_metas: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Return only ``tool_output_metas`` produced this turn.

    The state reducer ``accumulate_tool_output_meta`` is append-only, so
    by the time finalize runs ``state["tool_output_metas"]`` carries the
    full thread history. Feeding that into the deterministic confidence
    heuristic (or the judge's downgrade gate) lets a *prior* turn's
    failed tool call infect *this* turn's verdict — the FE shows
    "Tools returned sources but N round(s) included errors" on a turn
    whose own tools all succeeded.

    Each tool batch appends one meta per :class:`tool_call` (see
    :func:`tool_node._build_tool_output_metas`), in execution order. The
    current turn's metas are therefore the trailing N entries, where N
    is the sum of ``tool_calls`` across the turn's AIMessages. We never
    return more entries than ``all_metas`` actually contains, in case
    the reducer state lags message state (rare but possible after a
    checkpoint replay).
    """
    if not all_metas:
        return []
    expected = sum(
        len(getattr(m, "tool_calls", []) or []) for m in turn_messages if isinstance(m, AIMessage)
    )
    if expected <= 0:
        return []
    return list(all_metas[-expected:])


def _extract_final_answer(messages: list[BaseMessage]) -> str:
    """Extract the final non-tool-call AI response.

    Handles both string ``content`` and the list-of-content-blocks form
    returned by Anthropic Claude (extended thinking) and some Vertex AI
    multimodal flows. See :func:`coerce_message_text` for the rules.
    """
    for msg in reversed(messages):
        if not isinstance(msg, AIMessage):
            continue
        if getattr(msg, "tool_calls", None):
            continue
        text = coerce_message_text(msg.content)
        if text and text.strip():
            return text
    return ""


def _derive_intent(messages: list[BaseMessage]) -> tuple[str, str]:
    """Derive intent from domain tools called during the conversation.

    Looks up each tool name in the registry.  If any domain tool
    (category == RETRIEVAL or PERSONAL) was used, the intent is
    ``domain_search`` and the label is the tool's ``display_name``.

    Falls back to ``("general", "General Query")`` when no domain
    tools were called.
    """
    tool_names: list[str] = []
    for msg in messages:
        if isinstance(msg, ToolMessage):
            name = getattr(msg, "name", None)
            if name:
                tool_names.append(name)

    if not tool_names:
        return ("general", "General Query")

    domain_categories = {ToolCategory.RETRIEVAL, ToolCategory.PERSONAL}

    try:
        registry = get_tool_registry()
        for name in tool_names:
            registered = registry.get(name)
            if registered and registered.metadata.category in domain_categories:
                return ("domain_search", registered.metadata.display_name)
    except Exception:
        logger.debug("finalize_registry_lookup_failed", exc_info=True)

    return ("general", "General Query")


def _derive_lane_observed(tool_output_metas: list[dict[str, Any]]) -> str:
    """Spec 020 T042 — derive ``turn.lane_observed`` from called paradigms.

    Union of paradigms across ALL tool rounds in the turn (excluding
    UTILITY) per clarification C-006. Empty set → LLM_ONLY. Mixed
    paradigms that aren't a clean combination → UNDETERMINED.

    Input is ``state["tool_output_metas"]`` — a list of ToolOutputMeta
    dicts accumulated by the tool_node. Each carries ``tool_id`` which
    we resolve to a paradigm via the registry.
    """
    try:
        registry = get_tool_registry()
    except Exception:
        logger.debug("lane_observed_registry_lookup_failed", exc_info=True)
        return "UNDETERMINED"

    paradigms: set[str] = set()
    for meta in tool_output_metas or []:
        tid = meta.get("tool_id", "") if isinstance(meta, dict) else ""
        if not tid:
            continue
        registered = registry.get(tid)
        if registered is None:
            continue
        paradigm = registered.metadata.paradigm
        if paradigm == "UTILITY":
            continue
        paradigms.add(paradigm)

    if not paradigms:
        return "LLM_ONLY"
    if paradigms == {"INTERNAL_KB"}:
        return "INTERNAL"
    if paradigms == {"WEB"}:
        return "EXTERNAL"
    if paradigms == {"INTERNAL_KB", "WEB"}:
        return "HYBRID"
    return "UNDETERMINED"


def _collect_search_queries_from_metas(
    tool_output_metas: list[dict[str, Any]] | None,
) -> list[dict[str, str]]:
    """Extract search queries from append-only ``tool_output_metas``.

    ``tool_output_metas`` is populated once per tool batch in ``tool_node``
    (see :func:`_build_tool_output_metas`) and is protected by the
    ``accumulate_tool_output_meta`` reducer, so it is the authoritative
    record of every tool invocation on the turn — even when the reflect
    node or a rerun later rewrites ``AIMessage.tool_calls``. Scanning
    metas instead of messages keeps ``tool_sequence`` populated for graph /
    SQL turns even when reflect rewrites the AI message.

    We include entries without a captured ``query`` too (e.g. Neo4j
    graph-search calls whose primary arg isn't named ``query`` and no
    other priority key matched) so the ``tool_sequence`` attribute still
    reflects that the tool ran; ``query`` just becomes ``""`` in that
    case.
    """
    if not tool_output_metas:
        return []
    queries: list[dict[str, str]] = []
    for meta in tool_output_metas:
        if not isinstance(meta, dict):
            continue
        tool_id = str(meta.get("tool_id", "")).strip()
        if not tool_id:
            continue
        queries.append({"tool": tool_id, "query": str(meta.get("query", ""))})
    return queries


def _collect_search_queries(messages: list[BaseMessage]) -> list[dict[str, str]]:
    """Fallback: extract search queries from AIMessage tool_calls.

    Retained purely for checkpoint-replay compatibility: old checkpoints
    may not carry ``tool_output_metas``. New code paths should prefer
    :func:`_collect_search_queries_from_metas` which does not lose tool
    entries when reflect / rerun mutates the message stream.
    """
    queries: list[dict[str, str]] = []
    for msg in messages:
        if not isinstance(msg, AIMessage):
            continue
        for tc in getattr(msg, "tool_calls", []) or []:
            args = tc.get("args", {})
            query_text = args.get("query", "")
            if query_text:
                queries.append({"tool": tc.get("name", ""), "query": query_text})
    return queries


def _format_model_display_name(model_id: str) -> str:
    """Convert a LiteLLM model identifier to a human-friendly name."""
    short = model_id.rsplit("/", 1)[-1] if "/" in model_id else model_id
    return short.replace("-", " ").replace("_", " ").title()


# Numeric proxies for categorical <agent_metadata> levels. Used by acceptance
# gates, Phoenix dashboards, and any downstream that expects a 0..1 signal.
# Mapping is intentionally coarse so the categorical value remains the source
# of truth; the number is a deterministic projection, not an independent score.
_CONFIDENCE_SCORES: dict[str, float] = {
    "high": 0.9,
    "medium": 0.6,
    "low": 0.3,
    "unknown": 0.0,
    "not_applicable": 0.0,
}
_GROUNDING_SCORES: dict[str, float] = {
    "fully_grounded": 1.0,
    "partial": 0.5,
    "not_applicable": 0.0,
}


def _score_confidence(level: str | None) -> float | None:
    if level is None:
        return None
    return _CONFIDENCE_SCORES.get(level)


def _score_grounding(level: str | None) -> float | None:
    if level is None:
        return None
    return _GROUNDING_SCORES.get(level)


def _summarise_tool_metas(
    tool_output_metas: list[dict[str, Any]] | None,
) -> tuple[float, bool, int]:
    """Reduce per-tool metas to ``(max_relevance, has_any_errors, success_count)``.

    Used by the deterministic confidence path (and only there) to lift
    the catch-all 'medium / partial' verdict into something more
    informative when judge + envelope are both unavailable.
    """
    max_rel = 0.0
    has_errors = False
    success = 0
    for meta in tool_output_metas or []:
        if not isinstance(meta, dict):
            continue
        try:
            rel = float(meta.get("max_relevance_score", 0.0) or 0.0)
        except (TypeError, ValueError):
            rel = 0.0
        if rel > max_rel:
            max_rel = rel
        if meta.get("has_errors") or meta.get("status") == "error":
            has_errors = True
        if meta.get("status") == "success" and not meta.get("is_empty", False):
            success += 1
    return max_rel, has_errors, success


def _summarise_skill_metas(
    tool_output_metas: list[dict[str, Any]] | None,
) -> tuple[bool, bool]:
    """Reduce per-tool metas to ``(emitted_artifact, refused_with_clarification)``.

    Skill turns (``was_skill_dispatch=True``) bypass the judge — the
    judge has nothing to ground against (no retrieval contexts, just an
    artifact narration like "here's your deck"). Falling back to the
    retrieval-relevance heuristic is wrong: it caps confidence at
    ``medium`` even when the planner emitted a Pydantic-validated plan
    AND the renderer produced a byte-deterministic artifact — both
    structural guarantees stronger than any LLM-judge grounding score.

    This summariser distinguishes:
      * artifact emitted → ``plan_id`` present + ``status == "success"``
      * refusal with structured clarification → ``status ==
        "needs_clarification"`` (cleared a refusal cleanly; intermediate)
      * everything else (error, empty) → covered by the legacy path

    Empty / no-meta returns ``(False, False)``.
    """
    emitted_artifact = False
    refused_with_clarification = False
    for meta in tool_output_metas or []:
        if not isinstance(meta, dict):
            continue
        status = meta.get("status")
        if status == "success" and meta.get("plan_id"):
            emitted_artifact = True
        if status == "needs_clarification":
            refused_with_clarification = True
    return emitted_artifact, refused_with_clarification


def _compute_confidence_fields(
    parsed_confidence: str | None,
    parsed_grounding: str | None,
    parsed_reasoning: str,
    *,
    final_answer_present: bool,
    source_count: int,
    tool_rounds: int,
    gate_classification: str | None,
    tool_output_metas: list[dict[str, Any]] | None = None,
    was_skill_dispatch: bool = False,
) -> tuple[str, str, str]:
    """Return ``(confidence, grounding, reason)`` with deterministic fallbacks.

    This is the **deterministic fallback** path used when the parallel
    adaptive judge (see :mod:`retrieval_agent.graph.nodes.judge`) is
    disabled, skipped, times out, or errors.  When the judge succeeds,
    finalize uses its verdict instead and this function is bypassed for
    the confidence/grounding/reason fields.

    Priority order:
    1. Conversational turns (pure greeting / acknowledgement detected by
       the gate) → ``high`` / ``not_applicable``.  We know the answer is
       a pleasantry, so grounding is N/A but confidence is high — asking
       the judge to score a "hi!" reply is pure noise.
    2. Skill-dispatch turns (``was_skill_dispatch=True``) — judge is
       intentionally skipped (FR-019). Confidence is bound to the
       skill's STRUCTURAL signals (Pydantic-validated planner output +
       byte-deterministic renderer), not retrieval relevance. Successful
       artifact emission → ``high`` / ``fully_grounded``. Refusal with
       structured clarification → ``medium`` / ``not_applicable`` (UX
       handled cleanly; no artifact yet). Skill error / empty → fall
       through to legacy path.
    3. Use the agent self-declared ``<agent_metadata>`` envelope if
       present and valid (re-enabled in 018 §5.4). This is the LLM's own
       self-report; the parallel judge scores independently upstream and
       the caller picks whichever source it prefers when both are
       available.
    4. If the envelope is missing / malformed (older model, prompt
       caching edge case, streaming truncation):
       - No final answer → ``unknown`` / ``not_applicable``.
       - No tools were used → ``medium`` / ``not_applicable`` (creative or
         conversational reply; we can't judge grounding without tool data).
       - Tools were used and there are sources → ``medium`` / ``partial``
         (best-effort fallback).
       - Tools were used but produced zero sources → ``low`` / ``partial``.
    """
    if gate_classification == "conversational":
        return (
            "high",
            "not_applicable",
            "Gate classified turn as conversational (greeting / acknowledgement)",
        )

    # Skill-dispatch confidence — runs BEFORE the envelope check because
    # the agent's narration on a skill turn is not the source of truth;
    # the structural skill signals are. Even if the LLM self-declares
    # ``low`` (e.g. defensive boilerplate), a successful planner-emitted
    # plan + deterministic renderer is structurally stronger evidence.
    if was_skill_dispatch and final_answer_present and tool_output_metas:
        emitted_artifact, refused_with_clarification = _summarise_skill_metas(tool_output_metas)
        if emitted_artifact:
            return (
                "high",
                "fully_grounded",
                "Skill emitted a Pydantic-validated plan + deterministic artifact "
                "(judge skipped per FR-019)",
            )
        if refused_with_clarification:
            return (
                "medium",
                "not_applicable",
                "Skill refused with structured clarification — user input required "
                "before artifact can be produced",
            )
        # Errors / empty fall through to the generic source-count path
        # so the legacy ``low/partial`` semantics still hold.

    if parsed_confidence and parsed_grounding:
        return (
            parsed_confidence,
            parsed_grounding,
            parsed_reasoning or "Agent self-declared via <agent_metadata>",
        )

    if not final_answer_present:
        return (
            "unknown",
            "not_applicable",
            "No final answer extracted from agent output",
        )

    if tool_rounds == 0:
        return (
            "medium",
            "not_applicable",
            "Direct response without tools; metadata tag missing",
        )

    if source_count == 0:
        return (
            "low",
            "partial",
            "Tools invoked but returned no sources; metadata tag missing",
        )

    # Sources came back: lift the catch-all 'medium / partial' into something
    # informative using the per-tool metas we already accumulated. Never
    # claim 'high' without judge backing — but we can promote 'fully_grounded'
    # when relevance is strong, and demote to 'low' on tool errors.
    max_rel, has_errors, success = _summarise_tool_metas(tool_output_metas)
    if has_errors:
        return (
            "low",
            "partial",
            f"Tools returned sources but {tool_rounds} round(s) included errors; judge unavailable",
        )
    if max_rel >= 0.8:
        return (
            "medium",
            "fully_grounded",
            f"Tools returned strong matches (max relevance {max_rel:.2f}); judge unavailable",
        )
    if max_rel >= 0.5:
        return (
            "medium",
            "partial",
            f"Tools returned moderately relevant sources (max relevance {max_rel:.2f}); judge unavailable",
        )
    return (
        "medium",
        "partial",
        f"Tools returned {success} sourced result(s); relevance signals weak; judge unavailable",
    )


# ---------------------------------------------------------------------------
# Node
# ---------------------------------------------------------------------------


async def finalize_node(
    state: RetrievalState,
    config: RunnableConfig,
    *,
    store: Any = None,
) -> dict:
    """Compute final observability metadata from graph state.

    This node runs immediately before END on every path (agent and
    direct_response) and is the single place confidence / grounding /
    intent / latency / token counts are produced.

    Primary source of truth for **confidence and grounding** is the
    **parallel adaptive judge** (see :mod:`retrieval_agent.graph.nodes.judge`),
    fired early in the node body so its LLM call overlaps with local
    work (prompt-hash, memory writes, attribute emit). The judge is
    gated: skipped on conversational turns, empty answers, or zero
    tool rounds. On skip / timeout / exception, the deterministic
    fallback (see :func:`_compute_confidence_fields`) wins.

    Everything else is scanned deterministically from the message
    stream (token usage, tool rounds, intent from tool categories,
    timing). A legacy ``<agent_metadata>`` tag parser is retained
    purely as a checkpoint-replay safety net.

    Args:
        state: Current graph state with messages, tool_rounds, timing, errors.
        config: LangGraph RunnableConfig.
        store: Optional LangGraph store for cross-session memory writes.

    Returns:
        State update containing the completed ``execution_meta``.
    """
    # Capture the active OTel span AT NODE ENTRY — while the OpenInference
    # LangGraph instrumentor's per-node span is still current. We thread it
    # explicitly into every add_node_attributes call below so attributes
    # land on the ``finalize`` span even though we later await the parallel
    # judge (which can outlive the instrumentor's span boundary under the
    # current instrumentor contract).
    node_span = capture_current_span()

    try:
        messages: list[BaseMessage] = state.get("messages", [])
        graph_cfg = get_graph_config()

        # Slice messages to the current turn UP-FRONT. Without this, the
        # cost / token aggregation loops below sum across the entire
        # thread history (multi-turn bug: turn N reports cumulative
        # tokens / cost for turns 1..N). Anmol fixed the same pattern
        # for ``tool_output_metas`` via ``_slice_current_turn_tool_metas``;
        # we apply the message-level slicer earlier in the function so
        # every per-request statistic is naturally turn-scoped.
        turn_messages = slice_current_turn_messages(messages)

        # 1. Token usage: sum usage_metadata from AIMessages of the
        # current turn. LRA cost itself is no longer computed here —
        # each LRA node (gate / agent / direct_response / judge) emits
        # its own per-invocation cost entry via ``compute_llm_cost``
        # (cache-aware after spec-022 unification), and ``finalize``
        # derives ``lra_cost_usd`` from the filtered ``_cost_entries``
        # list further down. This keeps a single source of truth and
        # eliminates the historical "two cost calculators disagree"
        # divergence between this loop and ``cost_records``.
        input_tokens = output_tokens = reasoning_tokens = 0
        for msg in turn_messages:
            if not isinstance(msg, AIMessage):
                continue
            usage = getattr(msg, "usage_metadata", None)
            if usage:
                input_tokens += usage.get("input_tokens", 0)
                output_tokens += usage.get("output_tokens", 0)
                output_details = usage.get("output_token_details") or {}
                reasoning_tokens += int(output_details.get("reasoning") or 0)

        thinky_cost_usd, thinky_iterations, thinky_reasoning = _aggregate_thinky_usage(
            turn_messages
        )
        reasoning_tokens += thinky_reasoning
        # ``lra_cost_usd`` and ``total_cost_usd`` are computed below
        # after we filter ``_cost_entries`` to the current turn (see
        # the "aggregate cost entries + judge cost" block).

        # 2. Tool rounds
        #
        # ``state["tool_rounds"]`` uses a summing reducer, so on a
        # follow-up turn of a persisted thread it carries the cumulative
        # count from every previous turn. Downstream observability
        # (judge gate, confidence heuristic, intent derivation) cares
        # about *this turn's* activity only — otherwise a turn that
        # chose not to call any tools gets mis-scored based on prior
        # turns' history (018 regression). We derive the per-turn value
        # from the sliced message stream and keep the cumulative value
        # around purely for span attributes.
        cumulative_tool_rounds: int = state.get("tool_rounds", 0)
        # turn_messages already computed at top of node body (before
        # token / cost aggregation); reuse it here.
        tool_rounds: int = _count_turn_tool_rounds(turn_messages)
        max_tool_rounds: int = graph_cfg.max_tool_iterations

        # 3. Extract the final answer text
        final_answer = _extract_final_answer(messages)

        # 3a. PARALLEL JUDGE — fire as early as possible so it overlaps with
        # the rest of finalize (prompt-hash computation, memory writes,
        # span attribute writes).  Bounded by ``judge.timeout_ms`` and
        # awaited at step 3c with a deterministic fallback so finalize
        # never blocks longer than configured even on a hung provider.
        #
        # JUDGE GATING: we only run the judge for substantive tool-using
        # turns.  Scoring a "hi!" reply or a purely conversational
        # direct-response wastes tokens and produces noisy, uninformative
        # verdicts.  Skip reasons are recorded as a Phoenix attribute for
        # easy slicing.
        judge_cfg = get_judge_config()
        gate_classification = state.get("gate_classification")
        was_skill_dispatch = bool(state.get("was_skill_dispatch", False))
        judge_task: asyncio.Task | None = None
        judge_skip_reason = ""
        if not judge_cfg.enabled:
            judge_skip_reason = "disabled"
        elif not final_answer.strip():
            judge_skip_reason = "no_final_answer"
        elif gate_classification == "conversational":
            judge_skip_reason = "conversational_gate"
        elif tool_rounds == 0:
            judge_skip_reason = "no_tool_rounds"
        elif was_skill_dispatch:
            # FR-019 — skill turns ship narration, not a grounded answer
            # to score. _compute_confidence_fields uses skill structural
            # signals (plan_id + status) instead.
            judge_skip_reason = "skill_dispatch"

        # Mutable channel the judge fills with provider-reported token counts
        # on success. Always initialised so the attribute-emit block below
        # can reference it unconditionally. Left empty when the judge is
        # skipped or fails. Judge may also write string-typed diagnostics
        # (``model_used``, ``trimmed``, ``downgrade_reason``) so this is
        # intentionally typed as ``dict[str, Any]`` — numeric reads below
        # go through ``.get(k, 0)``.
        judge_usage: dict[str, Any] = {}
        judge_started_at: float | None = None

        # Read once — consumed by the judge (for the §5.5 downgrade heuristic)
        # and later re-used at step 7 for ``search_queries`` (see §5.3).
        # The state reducer is append-only across the whole thread, so we
        # MUST slice to the current turn before using these for confidence
        # / lane / search-query derivation. Otherwise a *prior* turn's
        # failed tool meta poisons *this* turn's verdict ("Tools returned
        # sources but N round(s) included errors" on a turn whose own
        # tools all succeeded).
        cumulative_tool_output_metas = state.get("tool_output_metas") or []
        tool_output_metas = _slice_current_turn_tool_metas(
            turn_messages, cumulative_tool_output_metas
        )

        if not judge_skip_reason:
            from .judge import judge_response  # local import — keeps node DAG flat

            judge_started_at = time.perf_counter()
            judge_task = asyncio.create_task(
                judge_response(
                    messages=messages,
                    final_answer=final_answer,
                    usage_out=judge_usage,
                    tool_rounds=tool_rounds,
                    tool_output_metas=tool_output_metas,
                ),
                name="finalize.parallel_judge",
            )

        # 3a-bis. PARALLEL FOLLOW-UPS — dispatched alongside the judge so
        # the two LLM calls overlap and wall-clock is bounded by the
        # slower of the two (both capped by their own timeouts). The
        # generator reads the question + final answer + tool trace and
        # returns 2-3 end-of-turn chip strings.
        #
        # FOLLOWUPS GATING: stricter than the judge. Skip on:
        #   - disabled
        #   - empty final answer
        #   - conversational gate (greetings don't need drill-downs)
        #   - zero tool rounds (no retrieval to pivot off)
        #   - pending clarification (turn is blocked on user input —
        #     chips would race the clarification card on the FE)
        #   - any errors accumulated this turn
        followups_cfg = get_followups_config()
        followups_task: asyncio.Task | None = None
        followups_skip_reason = ""
        followups_usage: dict[str, Any] = {}
        followups_started_at: float | None = None
        turn_errors = state.get("errors") or []
        clarification_pending = _turn_has_clarification_call(turn_messages)
        if not followups_cfg.enabled:
            followups_skip_reason = "disabled"
        elif not final_answer.strip():
            followups_skip_reason = "no_final_answer"
        elif gate_classification == "conversational":
            followups_skip_reason = "conversational_gate"
        elif tool_rounds == 0:
            followups_skip_reason = "no_tool_rounds"
        elif clarification_pending:
            followups_skip_reason = "clarification_pending"
        elif turn_errors:
            followups_skip_reason = "errors_present"

        if not followups_skip_reason:
            from .followups import generate_followups  # local import — parallels judge

            followups_started_at = time.perf_counter()
            followups_task = asyncio.create_task(
                generate_followups(
                    messages=messages,
                    final_answer=final_answer,
                    usage_out=followups_usage,
                ),
                name="finalize.parallel_followups",
            )

        # 3b. Parse the ``<agent_metadata>`` self-report envelope (re-enabled
        # in 018 §5.4). ``metadata_present`` tags the Phoenix span so an
        # operator can filter "agent skipped the envelope" traces at a
        # glance; ``metadata_malformed`` catches the case where the LLM
        # emitted the opening tag but the payload didn't pass the parser
        # (truncation / wrong enum / etc).
        parsed_conf, parsed_ground, parsed_reason = parse_agent_metadata(final_answer)
        metadata_present = parsed_conf is not None and parsed_ground is not None
        metadata_malformed = "<agent_metadata>" in final_answer.lower() and not metadata_present

        source_count = _count_sources(turn_messages)
        # Deterministic baseline — always computed so we have a value to use
        # if the judge times out / errors / is disabled. When the envelope
        # was parsed cleanly these values are the envelope's own values
        # (see :func:`_compute_confidence_fields`), so ``confidence_source``
        # flips from "deterministic" to "envelope" to keep Phoenix
        # dashboards honest about what actually produced the numbers.
        confidence, grounding, reason = _compute_confidence_fields(
            parsed_conf,
            parsed_ground,
            parsed_reason,
            final_answer_present=bool(final_answer.strip()),
            source_count=source_count,
            tool_rounds=tool_rounds,
            gate_classification=gate_classification,
            tool_output_metas=tool_output_metas,
            was_skill_dispatch=was_skill_dispatch,
        )
        confidence_source = "envelope" if metadata_present else "deterministic"

        # 4. Intent derived from tool categories actually invoked
        if gate_classification == "conversational":
            intent_type, intent_label = ("conversational", "Conversational")
        elif tool_rounds == 0 and not metadata_present:
            # Pure direct response path (tools disabled or agent chose not to use any)
            intent_type, intent_label = ("general", "General Query")
        else:
            intent_type, intent_label = _derive_intent(turn_messages)

        # 5. Total latency and retrieval/generation split
        start: float = state.get("_graph_start_time", 0.0)
        total_ms = round((time.monotonic() - start) * 1000) if start > 0 else 0
        if total_ms < 0 or total_ms > 300_000:
            total_ms = 0

        retrieval_ms: int = state.get("_tool_latency_ms", 0)
        generation_ms = max(0, total_ms - retrieval_ms)

        # 6. Model info — respect model_override when present, otherwise
        # report the task-specific model that actually produced the final
        # answer (gate_classification decides which LLM ran):
        #   - conversational  → direct_response_model (or primary as fallback)
        #   - substantive    → agent_model (or primary as fallback)
        # When the document-attachment fallback fired in agent_node /
        # direct_response_node (same priority ladder we mirror below), we
        # surface the effective model AND the configured one so the FE can
        # render the swap. Without this the UI badge shows the user's
        # selected model even though a different model actually answered.
        gen_cfg = get_generation_config()
        model_override = config.get("configurable", {}).get("model_override")
        if gate_classification == "conversational" and gen_cfg.direct_response_model:
            configured_model_id = gen_cfg.direct_response_model
        elif gen_cfg.agent_model:
            configured_model_id = gen_cfg.agent_model
        else:
            configured_model_id = gen_cfg.model

        # ``agent_node`` / ``direct_response_node`` set
        # ``_model_fallback_reason`` on the state update when the document
        # fallback fires. We can't re-derive from ``state.documents`` here
        # because those nodes clear it to ``[]`` after injection (to keep
        # megabytes of base64 out of the checkpoint).
        model_fallback_reason = state.get("_model_fallback_reason") or ""
        fallback_active = (
            bool(model_fallback_reason)
            and bool(gen_cfg.document_fallback_model)
            and not model_override
        )
        if model_override:
            model_id = model_override
            model_fallback_reason = ""
        elif fallback_active:
            model_id = gen_cfg.document_fallback_model
        else:
            model_id = configured_model_id
            model_fallback_reason = ""
        model_display = _format_model_display_name(model_id)

        # 7. Search queries issued during this turn.
        # Primary source: append-only ``tool_output_metas`` accumulated by
        # ``tool_node`` (closes 018 §5.3 — empty ``tool_sequence`` for graph/
        # SQL turns). Fallback: scan ``AIMessage.tool_calls`` for legacy
        # checkpoints that predate the metas field. ``tool_output_metas``
        # was already read above for the judge downgrade heuristic — we
        # re-use the same list here.
        search_queries = _collect_search_queries_from_metas(tool_output_metas)
        if not search_queries:
            search_queries = _collect_search_queries(messages)

        # 8. tool_error_count: count ToolMessages with status == "error"
        tool_error_count = sum(
            1
            for msg in messages
            if isinstance(msg, ToolMessage) and getattr(msg, "status", None) == "error"
        )

        # 9. Persona / template info from user_context
        user_ctx = state.get("user_context", {})
        tpl_id = user_ctx.get("template_id", "")
        tpl_name = user_ctx.get("template_name", "")

        # 10. Resolve parallel judge — wait up to ``judge.timeout_ms`` for the
        # task fired in step 3a.  On success: replace the deterministic
        # confidence/grounding/reason with the LLM verdict (single source of
        # truth for KPI dashboards).  On timeout / exception / skipped:
        # keep the deterministic values already computed at step 3b.
        judge_ran = False
        judge_latency_ms = 0
        if judge_task is not None:
            try:
                verdict = await asyncio.wait_for(
                    judge_task,
                    timeout=judge_cfg.timeout_ms / 1000.0,
                )
            except TimeoutError:
                verdict = None
                judge_skip_reason = "timeout"
                logger.warning(
                    "judge_timeout",
                    timeout_ms=judge_cfg.timeout_ms,
                    judge_model=judge_cfg.model,
                )
            except Exception:  # noqa: BLE001 - judge must never break finalize
                verdict = None
                judge_skip_reason = "exception"
                logger.warning("judge_await_failed", exc_info=True)
            finally:
                if not judge_task.done():
                    judge_task.cancel()

            # Timeout-fallback retry: outer wait_for cancels judge_task before
            # the judge node's own except can react, so the configured
            # fallback never fired on TimeoutError. Retry once against
            # fallback_model with a tight budget — Flash/Haiku land in 3-6s on
            # the same prompt and prevent the deterministic-fallback cliff.
            if verdict is None and judge_skip_reason == "timeout" and judge_cfg.fallback_model:
                from .judge import judge_response  # local — avoid cycle

                try:
                    verdict = await asyncio.wait_for(
                        judge_response(
                            messages=messages,
                            final_answer=final_answer,
                            usage_out=judge_usage,
                            tool_rounds=tool_rounds,
                            tool_output_metas=tool_output_metas,
                            force_model=judge_cfg.fallback_model,
                        ),
                        timeout=_JUDGE_TIMEOUT_FALLBACK_S,
                    )
                    if verdict is not None:
                        judge_skip_reason = ""
                        logger.info(
                            "judge_timeout_fallback_landed",
                            primary_model=judge_cfg.model,
                            fallback_model=judge_cfg.fallback_model,
                        )
                except (TimeoutError, Exception):  # noqa: BLE001
                    logger.warning(
                        "judge_timeout_fallback_also_failed",
                        primary_model=judge_cfg.model,
                        fallback_model=judge_cfg.fallback_model,
                    )

            # Wall-clock latency for the judge branch, whether it produced a
            # verdict or bailed.  Useful even on timeout/exception for Phoenix
            # dashboards (e.g. spotting providers that hang right at the
            # timeout boundary).
            if judge_started_at is not None:
                judge_latency_ms = max(
                    0,
                    int((time.perf_counter() - judge_started_at) * 1000),
                )

            if verdict is not None:
                confidence = verdict.confidence
                grounding = verdict.grounding
                reason = verdict.reasoning or reason
                confidence_source = "judge"
                judge_ran = True

        # 10a. Resolve parallel follow-ups — await the task fired in
        # step 3a-bis. On success: write the 2-3 chip strings into
        # ``suggested_followups`` on the state update. On timeout /
        # exception / skipped: empty list. The generator is defensive
        # (catches its own exceptions and returns None) but we keep the
        # explicit try/except around the await because ``wait_for``
        # itself can raise ``TimeoutError`` / ``CancelledError``.
        suggested_followups: list[str] = []
        followups_ran = False
        followups_latency_ms = 0
        if followups_task is not None:
            try:
                followups_result = await asyncio.wait_for(
                    followups_task,
                    timeout=followups_cfg.timeout_ms / 1000.0,
                )
            except TimeoutError:
                followups_result = None
                followups_skip_reason = "timeout"
                logger.warning(
                    "followups_timeout",
                    timeout_ms=followups_cfg.timeout_ms,
                    model=followups_cfg.model,
                )
            except Exception:  # noqa: BLE001 — must never break finalize
                followups_result = None
                followups_skip_reason = "exception"
                logger.warning("followups_await_failed", exc_info=True)
            finally:
                # Same rationale as the judge finally-block above —
                # guarantees no orphaned background task on client-
                # disconnect (CancelledError bypasses ``except Exception``).
                if not followups_task.done():
                    followups_task.cancel()

            if followups_started_at is not None:
                followups_latency_ms = max(
                    0,
                    int((time.perf_counter() - followups_started_at) * 1000),
                )

            if followups_result:
                suggested_followups = followups_result
                followups_ran = True

        # --- Spec 022: aggregate cost entries + judge cost ---
        # Multi-turn fix: ``_cost_entries`` uses an append-only reducer
        # (``accumulate_cost_entries``); on a checkpointed thread it
        # carries entries from prior turns. Filter to the current turn
        # via the ``created_at`` timestamp stamped by ``build_cost_entry``
        # against the request-fresh ``_graph_start_time``. Without this
        # filter, ``total_cost_usd`` reports cumulative cost across the
        # whole conversation and ``cost_records`` re-persists prior-turn
        # entries under the new correlation_id (duplicate rows).
        _all_cost_entries: list[dict] = list(state.get("_cost_entries") or [])
        _turn_start = float(state.get("_graph_start_time", 0.0) or 0.0)
        cost_entries: list[dict] = [
            e for e in _all_cost_entries if float(e.get("created_at", 0.0) or 0.0) >= _turn_start
        ]
        if judge_ran and judge_usage:
            from ..cost_tracking import build_cost_entry, infer_provider

            _j_model = str(judge_usage.get("model_used", judge_cfg.model or ""))
            _j_prov = infer_provider(_j_model)
            cost_entries.append(
                build_cost_entry(
                    provider=_j_prov,
                    model=_j_model,
                    node_name="judge",
                    input_tokens=judge_usage.get("input_tokens", 0),
                    output_tokens=judge_usage.get("output_tokens", 0),
                    cost_usd=judge_usage.get("cost_usd", 0.0),
                    cost_source=judge_usage.get("cost_source", "computed"),
                )
            )
        # Spec 022 unified totals — single source of truth.
        # ``cost_entries`` covers gate / agent / direct_response / judge
        # / Perplexity / AKB (filtered to the current turn). Thinky skill
        # costs ride on ToolMessage envelopes, captured separately by
        # ``_aggregate_thinky_usage``. The grand total is the sum of both.
        # ``lra_cost_usd`` is derived from entries with ``origin='lra'``
        # so the figure shown on ``ExecutionMeta`` is byte-equal to
        # ``SUM(cost_usd) FROM cost_records WHERE correlation_id=… AND origin='lra'``.
        lra_cost_usd = sum(e.get("cost_usd", 0.0) for e in cost_entries if e.get("origin") == "lra")
        total_cost_usd = sum(e.get("cost_usd", 0.0) for e in cost_entries) + thinky_cost_usd
        cost_breakdown = [
            {
                "provider": e.get("provider", ""),
                "model": e.get("model", ""),
                "node_name": e.get("node_name", ""),
                "cost_usd": e.get("cost_usd", 0.0),
                "origin": e.get("origin", "lra"),
                "cost_source": e.get("cost_source", "computed"),
                "input_tokens": e.get("input_tokens"),
                "output_tokens": e.get("output_tokens"),
                **({"tool_name": e["tool_name"]} if e.get("tool_name") else {}),
                **({"operation": e["operation"]} if e.get("operation") else {}),
            }
            for e in cost_entries
        ]

        meta: ExecutionMeta = ExecutionMeta(
            total_latency_ms=total_ms,
            retrieval_latency_ms=retrieval_ms,
            generation_latency_ms=generation_ms,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=input_tokens + output_tokens,
            reasoning_tokens=reasoning_tokens,
            total_cost_usd=total_cost_usd,
            lra_cost_usd=lra_cost_usd,
            thinky_cost_usd=thinky_cost_usd,
            thinky_iterations=thinky_iterations,
            tool_rounds=tool_rounds,
            max_tool_rounds=max_tool_rounds,
            confidence=confidence,
            confidence_score=_score_confidence(confidence),
            grounding=grounding,
            grounding_score=_score_grounding(grounding),
            confidence_reason=reason,
            intent_type=intent_type,
            intent_label=intent_label,
            source_count=source_count,
            model_id=model_id,
            model_display_name=model_display,
            configured_model_id=configured_model_id,
            model_fallback_reason=model_fallback_reason,
            search_queries=search_queries,
            template_id=tpl_id,
            template_name=tpl_name,
            cost_breakdown=cost_breakdown,
        )

        tool_sequence = [sq.get("tool", "") for sq in search_queries] if search_queries else []

        # Prompt hash: render actual system prompt content, then hash
        try:
            from .agent import _build_system_prompt as _build_prompt

            registry = get_tool_registry()
            agui_tools = state.get("tools") or []
            tool_ids = [t["name"] for t in agui_tools if isinstance(t, dict) and "name" in t]
            resolved_tools = registry.get_tools(tool_ids) if tool_ids else []
            rendered_prompt = _build_prompt(state, tools=resolved_tools, registry=registry)
            prompt_hash = compute_hash(rendered_prompt)
        except Exception:
            logger.debug("finalize_prompt_hash_failed", exc_info=True)
            prompt_hash = "unknown"

        settings_key = f"{model_id}|{gen_cfg.temperature}"

        cross_mem_cfg = graph_cfg.cross_session_memory
        cross_memory_signal_count = 0
        cross_memory_write_attempted = False
        cross_memory_user_id = ""
        cross_memory_skip_reason = ""
        resolved_store = resolve_runtime_store(config, store)
        if (
            cross_mem_cfg.enabled
            and cross_mem_cfg.auto_extract_preferences
            and resolved_store is not None
            and isinstance(user_ctx.get("user_id", ""), str)
            and user_ctx.get("user_id", "").strip()
            # FR-020: slash-driven skill turns contain a brief, not a
            # durable preference. ``/create-deck three slides in euros``
            # matches the currency regex and would persist EUR as a
            # cross-session preference the user never asked for. Skip
            # extraction on these turns — the preference signals that
            # matter arrive on the surrounding free-text turns anyway.
            and not was_skill_dispatch
        ):
            user_id = user_ctx["user_id"].strip()
            cross_memory_user_id = user_id
            pref_signals = extract_preference_signals(messages)
            profile_updates = infer_profile_updates(user_ctx)
            updates: dict[str, Any] = {}
            if pref_signals:
                updates.update(pref_signals)
            if profile_updates:
                updates["profile"] = profile_updates
            if updates:
                cross_memory_signal_count = len(updates.get("preferences", {}))
                cross_memory_signal_count += len(updates.get("profile", {}))
                cross_memory_signal_count += len(updates.get("_reset_fields", []))
                if updates.get("_reset_all"):
                    cross_memory_signal_count += 1
                cross_memory_write_attempted = True
                await write_user_memory(resolved_store, user_id, updates)

        # Surface skip-reason so ops can grep why a turn didn't write
        # preferences. Independent of the enabled/store flags above so
        # ``was_skill_dispatch`` skips are loud even on user_ids that
        # would normally trigger an extraction.
        if cross_mem_cfg.enabled and not cross_memory_write_attempted and was_skill_dispatch:
            cross_memory_skip_reason = "skill_dispatch"

        if cross_mem_cfg.enabled:
            logger.info(
                "cross_session_memory_finalize",
                store_available=resolved_store is not None,
                auto_extract_preferences=cross_mem_cfg.auto_extract_preferences,
                user_id_prefix=cross_memory_user_id[:12] if cross_memory_user_id else "",
                write_attempted=cross_memory_write_attempted,
                signal_count=cross_memory_signal_count,
                skip_reason=cross_memory_skip_reason,
            )

        # Spec 024 Track C — record the latest skill plan per (thread, skill)
        # so the next turn's agent can read it via ``get_latest_plan`` and
        # set ``prior_plan_id`` on the tool args when the user iterates.
        # Best-effort: any meta carrying ``plan_id`` advances the record.
        # Independent of the user-preference cross-session block above
        # because plan state is keyed by thread, not user.
        #
        # CRITICAL: the loop variable MUST NOT be named ``meta`` — that
        # name is bound at line 1049 to the ExecutionMeta dict this node
        # returns. A ``for meta in tool_output_metas`` loop rebinds the
        # outer ``meta`` to the last tool-output meta dict; subsequent
        # writes (``meta["lane_predicted"] = ...`` in the lane block
        # below, and the ``return {"execution_meta": meta}`` at the
        # bottom) then operate on the tool meta instead of the proper
        # ExecutionMeta. The API response loses every standard field —
        # including ``confidence_score`` — and the post-deploy
        # acceptance gate fails with ``confidence_coverage 0/6`` (build
        # 95343, Track C regression).
        #
        # The surrounding try/except is defensive: ``record_plan``
        # swallows store errors internally, but the import / iteration
        # around it has no other guard, so we honour the spec promise
        # ("Best-effort: any meta carrying plan_id advances the record")
        # by ensuring no failure here can poison the finalize return
        # value.
        try:
            if resolved_store is not None and tool_output_metas:
                from ..cross_session_memory import record_plan as _cs_record_plan

                thread_id = config.get("configurable", {}).get("thread_id") if config else None
                if thread_id:
                    for tool_meta in tool_output_metas:
                        plan_id = tool_meta.get("plan_id") if isinstance(tool_meta, dict) else None
                        if not plan_id:
                            continue
                        skill_id = tool_meta.get("tool_id") or ""
                        plan_summary = (
                            tool_meta.get("plan_summary") if isinstance(tool_meta, dict) else None
                        )
                        await _cs_record_plan(
                            resolved_store,
                            thread_id=str(thread_id),
                            skill_id=skill_id,
                            plan_id=str(plan_id),
                            summary=plan_summary if isinstance(plan_summary, dict) else None,
                        )
        except Exception:  # noqa: BLE001 - must never break finalize
            logger.warning("plan_record_block_failed", exc_info=True)

        # Spec 020 — lane observability (T041-T043). Emitted in every
        # flag state EXCEPT ``disabled`` (the classifier hasn't run and
        # there's no turn_intent to read).
        turn_cfg = get_graph_config().turn_intent
        lane_flag_state = turn_cfg.flag_state
        lane_attrs: dict[str, Any] = {}
        if lane_flag_state != "disabled":
            ti = state.get("turn_intent") if isinstance(state.get("turn_intent"), dict) else None
            observed = _derive_lane_observed(tool_output_metas)
            # tool_node_fn stashes verifier results in state.execution_meta
            # (via the LangGraph update-merge reducer) — read from there
            # rather than the local ``meta`` which is built from scratch.
            prior_meta = state.get("execution_meta") or {}
            verifier_action = str(prior_meta.get("lane_verifier_action", "") or "")
            hybrid_recovery_failed = bool(prior_meta.get("hybrid_recovery_failed", False))

            lane_attrs["turn.flag_state"] = lane_flag_state
            lane_attrs["turn.lane_observed"] = observed
            lane_attrs["turn.lane_verifier_action"] = verifier_action
            lane_attrs["turn.hybrid_recovery_failed"] = hybrid_recovery_failed
            if ti is not None:
                lane_attrs["turn.lane_predicted"] = ti.get("lane", "UNDETERMINED")
                lane_attrs["turn.classifier_confidence"] = float(
                    ti.get("lane_confidence", 0.0) or 0.0
                )
                lane_attrs["turn.internal_entity_evidence"] = json.dumps(
                    list(ti.get("internal_entity_evidence", []) or [])
                )
                lane_attrs["turn.external_signal_evidence"] = json.dumps(
                    list(ti.get("external_signal_evidence", []) or [])
                )
                lane_attrs["turn.classifier_evidence_mismatch"] = bool(
                    ti.get("evidence_mismatch", False)
                )
                lane_attrs["turn.classifier_confidence_below_floor"] = bool(
                    ti.get("confidence_below_floor", False)
                )
                # Spec 020 post-day-1: surface classifier-exception type on
                # the finalize span so dashboards can group the 8% error
                # rate by exception class without a second Phoenix query.
                error_type = ti.get("error_type", "")
                if error_type:
                    lane_attrs["turn.classifier_error_type"] = str(error_type)[:80]
            # Mirror observability attrs onto ExecutionMeta so clients
            # inspecting the response envelope can consume them too.
            if ti:
                meta["lane_predicted"] = ti.get("lane", "UNDETERMINED")
            meta["lane_observed"] = observed
            meta["classifier_confidence"] = (
                float((ti or {}).get("lane_confidence", 0.0) or 0.0) if ti else None
            )
            meta["lane_verifier_action"] = verifier_action
            meta["hybrid_recovery_failed"] = hybrid_recovery_failed

        add_node_attributes(
            "finalize",
            span=node_span,
            **{
                "execution.tool_sequence": json.dumps(tool_sequence),
                "execution.tool_rounds": tool_rounds,
                "execution.tool_rounds_cumulative": cumulative_tool_rounds,
                "execution.confidence": confidence,
                "execution.confidence_score": _score_confidence(confidence),
                "execution.grounding": grounding,
                "execution.grounding_score": _score_grounding(grounding),
                "execution.total_latency_ms": total_ms,
                "execution.retrieval_latency_ms": retrieval_ms,
                "execution.generation_latency_ms": generation_ms,
                "execution.input_tokens": input_tokens,
                "execution.output_tokens": output_tokens,
                "execution.tool_error_count": tool_error_count,
                "execution.confidence_source": confidence_source,
                "execution.intent_type": intent_type,
                "execution.intent_label": intent_label,
                "gate.classification": gate_classification or "unset",
                **lane_attrs,
                "judge.enabled": judge_cfg.enabled,
                "judge.model": judge_cfg.model if judge_cfg.enabled else "",
                "judge.ran": judge_ran,
                "judge.skip_reason": judge_skip_reason,
                "judge.latency_ms": judge_latency_ms,
                "judge.input_tokens": judge_usage.get("input_tokens", 0),
                "judge.output_tokens": judge_usage.get("output_tokens", 0),
                "judge.total_tokens": judge_usage.get("total_tokens", 0),
                # 018 §5.1 — prompt-budget diagnostics so an operator can spot
                # heavy turns that needed trimming or a fallback model at a
                # glance, without having to grep logs. ``model_used`` differs
                # from ``judge.model`` only when the fallback fired.
                "judge.model_used": str(judge_usage.get("model_used", "")),
                "judge.trimmed": str(judge_usage.get("trimmed", "false")),
                # 018 §5.5 — distinguishes "forced to fallback by budget"
                # (``overflow``) from "opportunistic simple-turn routing"
                # (``simple_turn``). Empty when the primary judge ran.
                "judge.downgrade_reason": str(judge_usage.get("downgrade_reason", "")),
                "followups.enabled": followups_cfg.enabled,
                "followups.model": followups_cfg.model if followups_cfg.enabled else "",
                "followups.ran": followups_ran,
                "followups.skip_reason": followups_skip_reason,
                "followups.latency_ms": followups_latency_ms,
                "followups.count": len(suggested_followups),
                "followups.input_tokens": followups_usage.get("input_tokens", 0),
                "followups.output_tokens": followups_usage.get("output_tokens", 0),
                "followups.total_tokens": followups_usage.get("total_tokens", 0),
                "followups.model_used": str(followups_usage.get("model_used", "")),
                "followups.trimmed": str(followups_usage.get("trimmed", "false")),
                "config.prompt_hash": prompt_hash,
                "config.settings_hash": compute_hash(settings_key),
                "config.model_id": model_id,
                "config.configured_model_id": configured_model_id,
                "config.model_fallback_reason": model_fallback_reason,
                "cross_session_memory.enabled": cross_mem_cfg.enabled,
                "cross_session_memory.store_available": resolved_store is not None,
                "cross_session_memory.write_attempted": cross_memory_write_attempted,
                "cross_session_memory.signal_count": cross_memory_signal_count,
                # Spec 022 — per-request cost tracking
                "execution.total_cost_usd": total_cost_usd,
                "execution.cost_breakdown": json.dumps(cost_breakdown),
                "execution.cost_entry_count": len(cost_entries),
                # Spec 022 follow-up — coarse cost tier for Phoenix
                # distribution charts (cheap / normal / expensive /
                # very_expensive). Filterable + chartable directly in
                # the UI without a Postgres roundtrip.
                "execution.cost_tier": classify_cost_tier(total_cost_usd),
            },
        )

        logger.info(
            "finalize_complete",
            total_latency_ms=total_ms,
            tokens=input_tokens + output_tokens,
            confidence=confidence,
            grounding=grounding,
            confidence_source=confidence_source,
            intent=intent_label,
            tool_rounds=tool_rounds,
            tool_rounds_cumulative=cumulative_tool_rounds,
            source_count=source_count,
            tool_error_count=tool_error_count,
            metadata_present=metadata_present,
            metadata_malformed=metadata_malformed,
            gate_classification=gate_classification or "unset",
            judge_ran=judge_ran,
            judge_skip_reason=judge_skip_reason,
            followups_ran=followups_ran,
            followups_skip_reason=followups_skip_reason,
            followups_count=len(suggested_followups),
        )

        # Spec 022 — fire-and-forget cost persistence
        if cost_entries:
            from ...api.cost_persistence import insert_cost_records
            from ...core.correlation import get_correlation_id

            _user_id = (user_ctx.get("user_id") or "").strip() or "anonymous"
            _configurable = config.get("configurable", {}) or {}
            _thread_id = _configurable.get("thread_id", "")
            # correlation_id is the cross-service X-Correlation-ID shared
            # by LRA, AKB, and Thinky.  Read synchronously here (before
            # create_task) so the resolved string is captured — do NOT
            # move get_correlation_id() inside the task body, as the
            # ContextVar may not propagate under thread-pool execution.
            _correlation_id = get_correlation_id()
            task = asyncio.create_task(
                insert_cost_records(
                    cost_entries,
                    correlation_id=_correlation_id,
                    user_id=_user_id,
                    thread_id=_thread_id,
                ),
                name="finalize.cost_persistence",
            )
            # Suppress "Task exception was never retrieved" warnings —
            # insert_cost_records already catches Exception internally,
            # but this is belt-and-suspenders for future changes.
            task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)

        # AI-595 follow-up — server-side strict-persona enforcement.
        # When the user-authored persona text matches a canonical strict
        # pattern (e.g. "ANSWER ONLY YES OR NO"), clamp the persisted
        # AIMessage content to the canonical reply so the user-visible
        # text matches what the conversation history will show on
        # follow-up turns. Critical: this runs AFTER judge_response,
        # generate_followups, and parse_agent_metadata have all
        # already received the unclamped ``final_answer`` — so
        # grounding/confidence/follow-up chips reflect the model's
        # full reasoning, not the clamp.
        clamped_persisted_content: str | None = None
        try:
            user_ctx = state.get("user_context") or {}
            persona_template_prompt = user_ctx.get("template_prompt", "") or ""
            if persona_template_prompt:
                from ...api.helpers import strip_agent_metadata_text
                from ...persona.strict_enforcement import (
                    clamp_final_answer,
                    is_strict_persona,
                )

                if is_strict_persona(persona_template_prompt):
                    answer_for_clamp = strip_agent_metadata_text(final_answer or "")
                    question_for_clamp = state.get("query", "") or ""
                    clamp_result = await clamp_final_answer(
                        answer=answer_for_clamp,
                        template_prompt=persona_template_prompt,
                        question=question_for_clamp,
                    )
                    if clamp_result.applied:
                        clamped_persisted_content = clamp_result.text
                        try:
                            add_node_attributes(
                                "persona_strict_enforcement",
                                **{
                                    "persona.strict.applied": True,
                                    "persona.strict.verdict": clamp_result.verdict or "",
                                    "persona.strict.classifier_path": (
                                        clamp_result.classifier_path or ""
                                    ),
                                    "persona.strict.original_length": (
                                        clamp_result.original_length
                                    ),
                                    "persona.strict.clamped_length": len(clamp_result.text),
                                    "persona.strict.surface": "finalize",
                                },
                            )
                        except Exception:  # noqa: BLE001 — never block finalize
                            logger.debug("strict_persona_finalize_span_attr_failed")
        except Exception:  # noqa: BLE001 — clamp must not break finalize
            logger.warning("strict_persona_clamp_in_finalize_failed", exc_info=True)

        # Persist per-turn stats on the latest AIMessage's
        # ``additional_kwargs`` so history reload can surface execution
        # metadata on every prior turn — not just the latest. Without
        # this, ``state.execution_meta`` and ``state.suggested_followups``
        # are top-level state fields that get overwritten each turn, so
        # /threads/{id}/state only carries the most recent values and
        # the FE has nothing to attach to earlier assistant messages.
        # The ``add_messages`` reducer replaces by id when the emitted
        # AIMessage shares an existing message's id, so we copy the
        # latest AIMessage with merged kwargs and let the reducer
        # update it in place.
        message_update: list[BaseMessage] = []
        try:
            messages_now = state.get("messages", []) or []
            last_ai: AIMessage | None = None
            for m in reversed(messages_now):
                if isinstance(m, AIMessage):
                    last_ai = m
                    break

            if last_ai is not None and last_ai.id:
                # Stamp turn-start (request entry) as ``lra_created_at`` so
                # history reload renders accurate timestamps. Falls back
                # to finalize time if request_started_at wasn't threaded
                # (e.g. unit tests that bypass copilot.py). Pre-existing
                # ``lra_created_at`` is preserved across re-finalize
                # (grounding-verifier rerun) so the user's perception of
                # "when this turn happened" stays stable.
                from datetime import datetime

                _configurable = config.get("configurable", {}) or {}
                _existing_kwargs = last_ai.additional_kwargs or {}
                _request_started_at = str(_configurable.get("request_started_at") or "")
                _created_at = (
                    _existing_kwargs.get("lra_created_at")
                    or _request_started_at
                    or datetime.now(UTC).isoformat()
                )

                merged_kwargs = {
                    **_existing_kwargs,
                    "lra_execution_meta": dict(meta),
                    "lra_suggested_followups": list(suggested_followups),
                    "lra_created_at": _created_at,
                }
                # ``request_span_id`` is the X-Trace-ID the API endpoint
                # returns — semantically a Phoenix span_id, not an AG-UI
                # run_id. Stored as ``lra_span_id`` so the feedback flow
                # can annotate the span directly without going through
                # the in-process run_id→span_id TTL cache (which expires
                # after 1h and doesn't survive multi-worker / restart).
                _request_span_id = str(_configurable.get("request_span_id") or "")
                if _request_span_id:
                    merged_kwargs["lra_span_id"] = _request_span_id

                # AI-595 follow-up — when strict-persona clamp ran, we
                # also rewrite the visible ``content`` so the persisted
                # checkpoint matches what the user actually saw on
                # screen. Subsequent turns then read the same text the
                # user did, instead of the model's leaked-past-persona
                # original. The ``<agent_metadata>`` envelope is
                # intentionally dropped from the clamped variant — it
                # was already consumed by parse_agent_metadata above.
                model_copy_update: dict[str, Any] = {"additional_kwargs": merged_kwargs}
                if clamped_persisted_content is not None:
                    model_copy_update["content"] = clamped_persisted_content

                message_update = [last_ai.model_copy(update=model_copy_update)]
        except Exception:  # noqa: BLE001 — sidecar persistence is best-effort
            logger.warning("finalize_per_msg_meta_persist_failed", exc_info=True)

        update: dict[str, Any] = {
            "execution_meta": meta,
            "suggested_followups": suggested_followups,
        }
        if message_update:
            update["messages"] = message_update
        return update

    except Exception:
        logger.error("finalize_node_error", exc_info=True)
        return {"execution_meta": {}, "suggested_followups": []}
