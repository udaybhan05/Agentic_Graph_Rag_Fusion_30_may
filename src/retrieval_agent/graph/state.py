"""LangGraph state definitions for the native tool calling (ReAct) architecture.

Uses LangGraph's built-in ``add_messages`` reducer for proper message handling.
The agent node generates AIMessages (with optional tool_calls), ToolNode
generates ToolMessages, and the loop continues until the agent responds
with plain text.

AG-UI Protocol Integration:
    - RetrievalState: Full internal state (messages, tools, ag_ui, user_context, errors)
    - PublicState: Filtered subset exposed via STATE_SNAPSHOT events
"""

import time
from typing import Annotated, Any, Literal, TypedDict

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.graph.message import add_messages


def accumulate_errors(current: list[str], new: list[str]) -> list[str]:
    """Reducer function to accumulate errors across nodes."""
    return current + new


def increment_tool_rounds(current: int | None, new: int) -> int:
    """Reducer that sums tool_rounds across tool node invocations."""
    return (current or 0) + new


def accumulate_latency(current: int | None, new: int) -> int:
    """Reducer that sums millisecond timings across tool batches."""
    return (current or 0) + new


def accumulate_tool_output_meta(
    current: list[dict[str, Any]] | None,
    new: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Reducer that appends tool-output metadata emitted per tool batch."""
    return (current or []) + (new or [])


def accumulate_cost_entries(
    current: list[dict[str, Any]] | None,
    new: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Reducer that appends per-invocation cost entries across graph nodes."""
    return (current or []) + (new or [])


# Valid confidence levels (self-declared by agent via <agent_metadata> tag).
CONFIDENCE_LEVELS = ("high", "medium", "low", "unknown", "not_applicable")

# Valid grounding levels (self-declared by agent via <agent_metadata> tag).
GROUNDING_LEVELS = ("fully_grounded", "partial", "not_applicable")


class ExecutionMeta(TypedDict, total=False):
    """Observability metadata computed deterministically by the finalize node.

    Fields populate progressively — mid-stream snapshots may be partial.
    The finalize node fills everything before END using:
      - Timing / token data scanned from the message stream.
      - Confidence / grounding / reasoning from the parallel adaptive judge
        first, falling back to a deterministic tool-evidence heuristic, and
        finally to the legacy ``<agent_metadata>`` tag as a
        checkpoint-replay safety net.
      - Intent derived from the tool categories actually invoked.
    """

    total_latency_ms: int
    retrieval_latency_ms: int
    generation_latency_ms: int
    input_tokens: int
    output_tokens: int
    total_tokens: int
    reasoning_tokens: int  # o-series / extended-thinking count; billed inside output_tokens
    # Cost surfaces alongside tokens + latency. ``total_cost_usd`` is the
    # sum; the two halves let support eyeball whether a long turn was
    # expensive because of LRA's own agent (reasoning cost) or a Thinky
    # skill call (generation cost).
    total_cost_usd: float
    lra_cost_usd: float
    thinky_cost_usd: float
    thinky_iterations: int
    tool_rounds: int
    max_tool_rounds: int
    confidence: str  # one of CONFIDENCE_LEVELS
    confidence_score: float | None  # numeric proxy of ``confidence`` for gates/dashboards
    grounding: str  # one of GROUNDING_LEVELS
    grounding_score: float | None  # numeric proxy of ``grounding``
    confidence_reason: str
    intent_type: str  # "domain_search" | "general" | "conversational"
    intent_label: str
    source_count: int
    model_id: str
    model_display_name: str
    # When a per-turn model swap fires (today: the document-attachment
    # fallback in ``agent_node`` / ``direct_response_node``), these report
    # what the user asked for vs. what actually ran so the FE can render
    # the delta — e.g. "Claude Sonnet 4.6 → Gemini 2.5 Flash (document)".
    # Absent when no swap happened; ``model_id`` then equals the
    # configured per-task model as before.
    configured_model_id: str
    model_fallback_reason: str  # e.g. "document_attachment"
    search_queries: list[dict[str, str]]
    template_id: str
    template_name: str

    # --- Spec 020: Tool-lane selection observability ---
    # These mirror the Phoenix span attributes defined in
    # ``specs/020-tool-lane-selection/contracts/observability-attributes.md``.
    # All optional; populated only when ``graph.turn_intent.flag_state``
    # is not ``"disabled"``.
    lane_predicted: str  # LLM_ONLY | INTERNAL | HYBRID | EXTERNAL | UNDETERMINED
    lane_observed: str  # derived from actually-called paradigms (excluding UTILITY)
    lane_verifier_action: (
        str  # pass | advisory_<reason> | short_circuit_<reason> | advisory_downgraded_<reason>
    )
    classifier_confidence: float | None
    hybrid_recovery_failed: bool
    # Spec 022: per-invocation cost line items (provider, model,
    # node_name, cost_usd, origin, [tool_name], [operation]). Mirrors
    # the Phoenix span attribute ``execution.cost_breakdown`` so
    # AG-UI / REST clients can render a per-line-item table.
    # ``total_cost_usd`` itself is declared higher in this TypedDict
    # alongside the LRA / Thinky split fields.
    cost_breakdown: list[dict[str, Any]]


class UserContext(TypedDict, total=False):
    """User context passed from frontend via CopilotKit properties.

    Populated in ``get_stream_kwargs`` from ``forwarded_props`` on each
    AG-UI request so that graph nodes can access user identity and
    document-scoping without reading the LangGraph config.
    """

    user_id: str  # For tracing/monitoring and personal_rag X-User-ID
    department: str  # Maps to allowed data sources
    role: str  # Level of access (user/admin)
    template_id: str  # Prompt template UUID (for logging/analytics)
    template_name: str  # Persona display name (round-tripped for FE PersonaBadge)
    template_prompt: str  # Persona instructions appended to system prompt


# Spec 020 tool-lane labels. ``UNDETERMINED`` is an explicit fall-through
# when the classifier cannot commit confidently — do not fold it into
# any of the other four.
LANE_LABELS = ("LLM_ONLY", "INTERNAL", "HYBRID", "EXTERNAL", "UNDETERMINED")


class TurnIntent(TypedDict, total=False):
    """Spec 020 classifier output mirrored onto RetrievalState.

    Populated by the extended ``conversational_gate_node`` when the
    operational flag is not ``"disabled"``. Shape matches
    ``ConversationalGateResult``'s new lane fields (see
    ``specs/020-tool-lane-selection/contracts/classifier-output-schema.md``).
    """

    lane: str  # one of LANE_LABELS
    lane_confidence: float  # 0.0 - 1.0
    reasoning: str  # <= 280 chars
    internal_entity_evidence: list[str]
    external_signal_evidence: list[str]
    user_owned_info_missing: bool
    # Set to True by ``_apply_turn_intent_invariants`` when the raw
    # classifier output violated the evidence invariants and lane was
    # coerced to UNDETERMINED at the state-write boundary.
    evidence_mismatch: bool
    # Set to True when ``lane_confidence`` fell below the configured
    # ``short_circuit_confidence_floor`` — the verifier softens to
    # advisory instead of short-circuiting on HYBRID mismatch.
    confidence_below_floor: bool


class PublicState(TypedDict, total=False):
    """State exposed to AG-UI frontends via STATE_SNAPSHOT events.

    This TypedDict defines the subset of RetrievalState visible to
    frontend applications.  Internal fields (tools, ag_ui, user_context)
    are excluded.

    Usage:
        Configure as output schema when creating the StateGraph:
        >>> graph = StateGraph(RetrievalState, output_schema=PublicState)
    """

    query: str
    """The current user question being answered."""

    messages: list[BaseMessage]
    """Conversation history including tool calls and results."""

    errors: list[str]
    """Accumulated errors from all nodes (non-fatal)."""

    execution_meta: ExecutionMeta
    """Observability metadata (tokens, timing, confidence, intent)."""

    suggested_followups: list[str]
    """End-of-turn follow-up question chips.

    Populated by the parallel follow-ups generator in ``finalize`` on
    substantive tool-using turns; empty list otherwise (conversational
    turns, clarification turns, zero-tool-round turns, errors, generator
    failure/timeout). Each item is a plain question string; the FE
    renders them as clickable chips that each send a new user message
    verbatim. See ``docs/contracts/agent-ui-suggested-followups.md``.
    """


class RetrievalState(TypedDict):
    """State passed through the retrieval graph (ReAct pattern).

    The agent node reads ``tools`` to know which tools to bind,
    ``messages`` for conversation history, and ``ag_ui``/``user_context``
    for request-scoped context.  Everything else is derived from the
    message stream (tool calls, tool results, final text).

    Attributes:
        query: The current user question
        messages: Conversation history (add_messages reducer)
        errors: Accumulated non-fatal errors
        user_context: User metadata from CopilotKit properties
        tools: AG-UI tools array from RunAgentInput.tools
        ag_ui: AG-UI namespace with tools and context
        documents: Uploaded documents (raw base64) injected via useCoAgent for multimodal LLM
    """

    # Current query
    query: str

    # Conversation history – uses LangGraph's native add_messages reducer
    messages: Annotated[list[BaseMessage], add_messages]

    # Error accumulator
    errors: Annotated[list[str], accumulate_errors]

    # User context (bound to thread via CopilotKit properties)
    user_context: UserContext

    # AG-UI Protocol fields (CopilotKit native)
    tools: list[dict[str, Any]]  # AG-UI tools array from RunAgentInput.tools
    ag_ui: dict[str, Any]  # AG-UI namespace with tools and context

    # Documents uploaded by user (raw base64 from frontend useCoAgent).
    # The LLM processes these natively as multimodal input.
    # Each document: { id, name, mimeType, data (base64), sizeBytes }
    documents: list[dict[str, Any]]

    # --- Observability fields ---
    tool_rounds: Annotated[int, increment_tool_rounds]
    _tool_latency_ms: Annotated[int, accumulate_latency]
    tool_output_metas: Annotated[list[dict[str, Any]], accumulate_tool_output_meta]
    _cost_entries: Annotated[list[dict[str, Any]], accumulate_cost_entries]
    _graph_start_time: float
    # Set by ``agent_node`` / ``direct_response_node`` when a per-turn
    # model swap fires so ``finalize_node`` can report both the
    # configured model and the effective one — ``state.documents`` is
    # cleared after injection and can't be inspected retroactively.
    # Populated values today: ``"document_attachment"``. Absent when no
    # swap happened.
    _model_fallback_reason: str
    execution_meta: ExecutionMeta

    # End-of-turn follow-up chips — populated by the parallel follow-ups
    # generator in ``finalize_node`` and mirrored into ``PublicState`` so
    # AG-UI clients read them off the final ``STATE_SNAPSHOT`` event.
    # Empty list when skipped (conversational turns, clarification turns,
    # zero tool rounds, errors) or when the generator times out / fails.
    suggested_followups: list[str]

    # Conversational gate classification. Set by ``conversational_gate_node``
    # to either ``"conversational"`` or ``"substantive"``; read by
    # ``finalize_node`` to decide whether to invoke the parallel judge and to
    # choose deterministic fallbacks.
    gate_classification: Literal["conversational", "substantive"] | None

    # True when ``slash_dispatch_node`` forged a synthetic tool-call for a
    # Thinky Actions skill and bypassed the agent LLM's tool-picking pass.
    # Downstream consumers (preference extraction, adaptive judge, online
    # evaluation) gate themselves on this so they do not score / persist
    # signals derived from a slash-driven artifact turn, which:
    #   - has no genuine user information-need in the trailing text the
    #     gate would normally classify (preference extractor would e.g.
    #     pick up "euros" from ``/create-deck three slides in euros`` and
    #     persist EUR as a durable cross-session preference; see FR-020);
    #   - has no grounded factual answer for the judge to score (final
    #     AI narration is just "here's your deck"; see FR-019).
    # Set exactly once per graph run by ``slash_dispatch_node``. The
    # conversational_gate / agent paths never flip it back.
    was_skill_dispatch: bool

    # Spec 020 — tool-lane classifier output. ``None`` when the gate
    # did not run, timed out, emitted malformed output, or when the
    # operational flag is ``"disabled"``. Populated otherwise by the
    # extended ``conversational_gate_node``; consumed by
    # ``_verify_lane_alignment`` in ``tool_node`` and by the agent
    # prompt assembly when the flag is ``"guided"`` or ``"enforced"``.
    turn_intent: "TurnIntent | None"

    # Slash-dispatch hint set by ``slash_dispatch_node`` when a slash
    # matched a Thinky Actions skill. The agent reads this from state
    # to inject a brief block into its system prompt naming the target
    # skill and reminding it to gather context first if helpful — so
    # the user's original ``HumanMessage`` (e.g. "/create-deck about
    # emagine") stays unmodified and the FE displays the user's actual
    # input rather than an internal rewrite. Cleared (set to None) on
    # every non-slash turn.
    slash_dispatch_hint: "dict[str, str] | None"

    # Skills that are iteration-eligible this turn — i.e. the user has
    # previously dispatched them in this thread, so cross-session memory
    # carries a ``prior_plan_id``. Written by ``agent_node`` after the
    # store fetch; read by ``tool_node`` as the second layer of the
    # slash-only gate (defence in depth — ``agent_node`` already filters
    # the bind list, but if a stale tool_call sneaks through we refuse
    # at execution time too). Empty list when no iteration is in play.
    iteration_eligible_skill_ids: list[str]


def create_initial_state(
    query: str,
    history: list[BaseMessage] | None = None,
    user_context: UserContext | None = None,
    tools: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Create initial state for a new retrieval query.

    Args:
        query: The user's question
        history: Previous conversation messages
        user_context: User metadata (id, department, role)
        tools: AG-UI format tools array

    Returns:
        Initial state dict for graph invocation
    """
    messages: list[BaseMessage] = list(history) if history else []
    messages.append(HumanMessage(content=query))

    return {
        "query": query,
        "messages": messages,
        "errors": [],
        "user_context": user_context or UserContext(),
        "tools": tools or [],
        "ag_ui": {},
        "documents": [],
        "tool_rounds": 0,
        "_tool_latency_ms": 0,
        "tool_output_metas": [],
        "_graph_start_time": time.monotonic(),
        "execution_meta": {},
        "gate_classification": None,
        "turn_intent": None,
        "was_skill_dispatch": False,
        "slash_dispatch_hint": None,
        "iteration_eligible_skill_ids": [],
    }


def format_history_for_prompt(
    messages: list[BaseMessage],
    max_turns: int = 5,
    max_chars_per_message: int = 500,
) -> str:
    """Format conversation history for inclusion in LLM prompt.

    Args:
        messages: List of conversation messages
        max_turns: Maximum number of previous turns to include
        max_chars_per_message: Maximum characters per message

    Returns:
        Formatted string representation of history
    """
    if not messages:
        return ""

    recent_messages = messages[-(max_turns * 2) :]

    formatted_parts = []
    for msg in recent_messages:
        content = ""
        role = "Unknown"

        if hasattr(msg, "content"):
            raw_content = msg.content
            if isinstance(raw_content, str):
                content = raw_content
            elif isinstance(raw_content, list):
                text_parts = [
                    item.get("text", "") if isinstance(item, dict) else str(item)
                    for item in raw_content
                ]
                content = " ".join(text_parts)
            else:
                content = str(raw_content) if raw_content else ""

        if isinstance(msg, HumanMessage):
            role = "User"
        elif isinstance(msg, AIMessage):
            role = "Assistant"
        elif hasattr(msg, "type"):
            msg_type = msg.type if hasattr(msg, "type") else ""
            if msg_type == "human":
                role = "User"
            elif msg_type in ("ai", "assistant"):
                role = "Assistant"

        if content.strip():
            if len(content) > max_chars_per_message:
                content = content[:max_chars_per_message] + "..."
            formatted_parts.append(f"{role}: {content}")

    return "\n".join(formatted_parts)


def create_thread_config(thread_id: str) -> dict[str, Any]:
    """Create config with thread ID for checkpointing.

    Args:
        thread_id: Unique identifier for the conversation

    Returns:
        Config dict for graph invocation
    """
    return {
        "configurable": {
            "thread_id": thread_id,
        }
    }
