"""Conversational gate node -- fast LLM classifier for greetings/pleasantries.

Routes pure conversational messages (greetings, thanks, pleasantries) to
``direct_response`` without invoking the full agent pipeline, saving ~94%
of tokens and 1.5-4 seconds of latency per greeting.

Uses the per-task gate model (configured via ``generation.gate_model``)
for a single, non-streaming structured LLM call.  Falls back to the primary
model when no gate model is configured.

CRITICAL DESIGN RULE:
    Context-dependent follow-ups ("yes", "tell me more", "what about X?")
    MUST be classified as ``substantive`` even when they look like simple
    chat.  The gate receives recent conversation history (last 3 turns) to
    make this distinction.
"""

from typing import Any, Literal

import structlog
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.types import Command
from pydantic import BaseModel, Field

from ...core.config import get_generation_config, get_graph_config
from ...core.instance_metadata import get_metadata_store
from ...generation.llm import LLMGenerator
from ...observability.attributes import add_node_attributes, capture_current_span
from ..state import RetrievalState, TurnIntent

logger = structlog.get_logger()

# Maximum conversation history turns to include for context disambiguation
_MAX_HISTORY_TURNS = 3


class ConversationalGateResult(BaseModel):
    """Structured output from the conversational gate LLM.

    Spec 020 extended this from two fields (classification, confidence) to
    also carry a lane classification. All new fields have defaults so the
    schema is forward-compatible — when the operational flag is
    ``disabled`` the lane block is not injected into the prompt and the
    LLM naturally leaves the new fields at their defaults.
    """

    classification: Literal["conversational", "substantive"] = Field(
        description=(
            "conversational = pure greeting/pleasantry with no information need. "
            "substantive = any message that references prior context, asks a question, "
            "requests information, or continues a prior topic."
        ),
    )
    confidence: float = Field(
        ge=0.0,
        le=1.0,
        description="Confidence in the classification (0.0 to 1.0).",
    )

    # --- Spec 020 lane fields (see contracts/classifier-output-schema.md) ---
    lane: Literal["LLM_ONLY", "INTERNAL", "HYBRID", "EXTERNAL", "UNDETERMINED"] = Field(
        default="UNDETERMINED",
        description=(
            "Tool-lane classification. LLM_ONLY = self-reference / pure computation; "
            "INTERNAL = KB-native facts; HYBRID = internal entity + outside-world signal; "
            "EXTERNAL = pure outside-world; UNDETERMINED = signals conflict or insufficient."
        ),
    )
    lane_confidence: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Classifier self-confidence in the lane choice (0.0 - 1.0).",
    )
    reasoning: str = Field(
        default="",
        description=(
            "Short human-readable rationale for the lane choice. The prompt "
            "asks the LLM to keep this under ~280 chars; the consumer in "
            "``_apply_turn_intent_invariants`` slices it to 280 chars for "
            "telemetry, so no schema-level cap is needed here. A schema "
            "``max_length`` was previously enforced and caused recurring "
            "Instructor retries → ``conversational_gate_fallback`` whenever "
            "the LLM overshot, costing the gate's ~94% token / 1.5-4s "
            "latency win on greetings."
        ),
    )

    internal_entity_evidence: list[str] = Field(
        default_factory=list,
        max_length=6,
        description="Tokens/phrases from the message or history that signal internal-KB relevance.",
    )
    external_signal_evidence: list[str] = Field(
        default_factory=list,
        max_length=6,
        description="Tokens/phrases that signal outside-world relevance (news, market, sentiment, recency).",
    )
    user_owned_info_missing: bool = Field(
        default=False,
        description="True when the turn cannot be answered without information only the user can supply.",
    )


_GATE_BASE_PROMPT = (
    "You are a message classifier. Your ONLY job is to decide whether a user "
    "message is a pure greeting/pleasantry (conversational) or something that "
    "needs knowledge retrieval (substantive).\n\n"
    "RULES:\n"
    "1. 'conversational' = ONLY pure greetings, thanks, farewells, or small talk "
    "with ZERO information need. Examples: 'Hi!', 'Thanks!', 'Good morning', "
    "'How are you?', 'Have a nice day'.\n"
    "2. 'substantive' = EVERYTHING ELSE, including:\n"
    "   - Any message that references prior conversation (e.g. 'yes', 'tell me more', "
    "'what about the other option?', 'can you elaborate?')\n"
    "   - Messages that START with a greeting but ALSO ask a question "
    "(e.g. 'Hey, what are the billing plans?')\n"
    "   - Follow-up confirmations or corrections ('Yes, that one', 'No, I meant X')\n"
    "   - Anything expressing an information need, however brief\n"
    "3. When in doubt, classify as 'substantive'. False positives (routing a real "
    "question to direct_response) are FAR worse than false negatives.\n"
    "4. If conversation history shows an ongoing topic, short messages like 'ok', "
    "'sure', 'thanks' that follow a substantive exchange are 'substantive' — the "
    "user is likely continuing the conversation, not just being polite."
)


# Spec 020 — lane definitions injected on top of the base prompt when the
# operational flag is not ``disabled``. Semantic descriptions only; the
# classifier decides based on meaning, not keyword matching.
_LANE_DEFINITIONS_BLOCK = (
    "\n\n"
    "ADDITIONALLY, on substantive turns, classify the turn into one of five lanes:\n\n"
    "- LLM_ONLY: the turn can be answered from conversation context alone with no "
    "new world-facts or KB lookup. Three typical shapes (semantic, not a keyword list):\n"
    "    * Self-reference to YOUR own prior output — the user wants it rephrased, "
    "simplified, shortened, expanded, clarified, or translated. Markers include "
    "'that', 'above', 'your answer', 'what you said', 'rephrase', 'simplify', "
    "'shorter', 'in bullet points', 'in one sentence', 'what did you mean by X'.\n"
    "    * Pure computation/conversion on numbers or inputs ALREADY visible in the "
    "conversation — arithmetic, unit conversion expressible inline, percentage of a "
    "cited figure. If the computation needs a rate/exchange lookup, it's NOT "
    "LLM_ONLY (a utility tool handles those).\n"
    "    * Creative transform of conversation-visible content — 'draft an email "
    "from those bullet points', 'turn that outline into a slide title', 'write it "
    "in a more formal tone'.\n"
    "  If the user asks a new factual question alongside the self-reference "
    "(mixed turn like 'simplify that AND also tell me who manages the Denmark "
    "team'), the substantive part wins — classify as INTERNAL / HYBRID / EXTERNAL "
    "on the new question, NOT as LLM_ONLY.\n"
    "- INTERNAL: user asks for facts native to this deployment's knowledge base — "
    "entities, rates, documents, people, relationships — with no outside-world framing.\n"
    "- HYBRID: user asks about an internal entity but the question is about "
    "outside-world facts (news, market reception, press, public perception, trend, "
    "recent activity, sentiment).\n"
    "- EXTERNAL: user asks about the outside world and no internal entity is "
    "relevant (weather, public news, market prices, general knowledge).\n"
    "- UNDETERMINED: signals conflict or are insufficient. Prefer UNDETERMINED over "
    "a confident-wrong guess — it lets downstream fall back to the full agent prompt.\n\n"
    "Decide semantically, not by keyword matching. Phrasing variations like "
    "'how is X perceived', 'what people are saying about X', 'X in the press lately', "
    "'market performance', 'trend for X' are all external signals even when the "
    "literal words 'news' / 'latest' are absent. 'Our consultancy', 'we', 'my team' "
    "are meta-references to deployment-owned entities.\n\n"
    "On conversational turns (greetings, thanks, pure acknowledgements), set "
    "lane to LLM_ONLY and leave evidence lists empty.\n\n"
    "Populate ``internal_entity_evidence`` and ``external_signal_evidence`` with up "
    "to six short tokens/phrases from the message or history that triggered each "
    "side. Empty list means 'no evidence of that side'. Keep ``reasoning`` under "
    "280 chars; do NOT wrap it in any markup tags."
)


def _resolve_gate_prompt(flag_state: str) -> str:
    """Return the gate's system prompt — base alone, or base + lane block.

    The lane block is part of the cacheable static prefix so it does
    not bust the LLM-provider's prompt cache as long as ``flag_state``
    is stable across requests (it is — config is per-process).
    """
    if flag_state == "disabled":
        return _GATE_BASE_PROMPT
    return _GATE_BASE_PROMPT + _LANE_DEFINITIONS_BLOCK


# Retained for test import stability and external references. When the
# feature is disabled this equals the original pre-020 prompt; when
# enabled it includes the lane-definitions block.
GATE_SYSTEM_PROMPT = _GATE_BASE_PROMPT


def _format_history_for_gate(messages: list[BaseMessage]) -> str:
    """Extract the last N human/AI turns for gate context.

    Only includes text content — tool calls and tool messages are stripped
    to keep the prompt small (~200 tokens total budget).
    """
    relevant: list[tuple[str, str]] = []
    for msg in messages:
        if isinstance(msg, HumanMessage):
            content = msg.content if isinstance(msg.content, str) else ""
            if content.strip():
                relevant.append(("User", content[:200]))
        elif isinstance(msg, AIMessage) and not getattr(msg, "tool_calls", None):
            content = msg.content if isinstance(msg.content, str) else ""
            if content.strip():
                relevant.append(("Assistant", content[:200]))

    # Take last N turns (each turn = one entry)
    recent = relevant[-(_MAX_HISTORY_TURNS * 2) :]
    if not recent:
        return "(no prior conversation)"

    return "\n".join(f"{role}: {text}" for role, text in recent)


# Lazy singleton to avoid re-initialization per call
_gate_generator: LLMGenerator | None = None


def _get_gate_generator() -> LLMGenerator:
    global _gate_generator
    if _gate_generator is None:
        _gate_generator = LLMGenerator()
    return _gate_generator


def _resolve_gate_model() -> str | None:
    """Return the per-task gate model if configured, else None (use primary)."""
    cfg = get_generation_config()
    return cfg.gate_model or None


def _resolve_akb_vocabulary(state: RetrievalState, cap: int) -> list[str]:
    """Resolve the live AKB vocabulary from tools bound in this turn.

    Iterates the request-time ``state["tools"]`` array, resolves each
    entry to an AKB base_url via the instance_metadata store, and unions
    the per-instance vocabularies under a shared cap.

    Empty when no tools are bound, no KB base_urls are reachable, or the
    metadata store is not initialized. An empty vocabulary is fine —
    the classifier prompt falls back to generic semantic judgment.
    """
    store = get_metadata_store()
    if not store.is_initialized:
        return []
    base_urls = store.list_base_urls()
    if not base_urls:
        return []

    # Union across all known AKB instances. For single-tenant deployments
    # this is typically one URL.
    combined: list[str] = []
    seen: set[str] = set()
    for base_url in base_urls:
        for item in store.get_entity_vocabulary(base_url, cap=cap):
            key = item.casefold()
            if key in seen:
                continue
            seen.add(key)
            combined.append(item)

    # Re-apply the cap on the unioned set (whitespace-token proxy to match
    # get_entity_vocabulary's accounting).
    out: list[str] = []
    used = 0
    for item in combined:
        tok = max(1, len(item.split()))
        if used + tok > cap:
            break
        out.append(item)
        used += tok
    return out


def _apply_turn_intent_invariants(result: ConversationalGateResult) -> TurnIntent:
    """Enforce the data-model.md §TurnLane invariants at the state boundary.

    Catches classifier outputs that pass Instructor's schema but contradict
    the semantic invariants (INTERNAL without internal evidence, HYBRID
    without both evidences, EXTERNAL with strong internal evidence). On
    violation the lane is coerced to UNDETERMINED and
    ``evidence_mismatch=True`` is flagged for observability.
    """
    lane = result.lane
    internal_ev = list(result.internal_entity_evidence)
    external_ev = list(result.external_signal_evidence)
    evidence_mismatch = False

    # Invariant 2: INTERNAL must have internal evidence
    if lane == "INTERNAL" and not internal_ev:
        lane = "UNDETERMINED"
        evidence_mismatch = True

    # Invariant 3: HYBRID must have both evidences
    if lane == "HYBRID" and (not internal_ev or not external_ev):
        lane = "UNDETERMINED"
        evidence_mismatch = True

    # Invariant 4: EXTERNAL should not carry strong internal evidence.
    # We treat "strong" conservatively — any non-empty internal list
    # plus non-empty external demotes to UNDETERMINED so the agent prompt
    # can sort it out.
    if lane == "EXTERNAL" and internal_ev and external_ev:
        lane = "UNDETERMINED"
        evidence_mismatch = True

    graph_cfg = get_graph_config()
    confidence_below_floor = (
        result.lane_confidence < graph_cfg.turn_intent.short_circuit_confidence_floor
    )

    ti: TurnIntent = {
        "lane": lane,
        "lane_confidence": float(result.lane_confidence),
        "reasoning": result.reasoning.strip()[:280],
        "internal_entity_evidence": internal_ev[:6],
        "external_signal_evidence": external_ev[:6],
        "user_owned_info_missing": bool(result.user_owned_info_missing),
        "evidence_mismatch": evidence_mismatch,
        "confidence_below_floor": confidence_below_floor,
    }
    return ti


async def conversational_gate_node(
    state: RetrievalState,
) -> Command[Literal["agent", "direct_response"]]:
    """Classify the latest user message and route accordingly.

    Returns a ``Command`` that either:
    - Routes to ``direct_response`` (conversational) with ``gate_classification`` set
    - Routes to ``agent`` (substantive) with ``gate_classification`` set

    The gate NEVER produces user-visible output — it only sets
    ``gate_classification`` in state and decides the next node.
    """
    # Pin the LangGraph node span up-front so post-LLM attribute writes
    # don't land on the outer HTTP span. See attributes.capture_current_span.
    node_span = capture_current_span()
    messages: list[BaseMessage] = state.get("messages", [])

    # Extract the current user message
    current_message = ""
    for msg in reversed(messages):
        if isinstance(msg, HumanMessage):
            if isinstance(msg.content, str):
                current_message = msg.content
            elif isinstance(msg.content, list):
                text_parts = [
                    item.get("text", "")
                    for item in msg.content
                    if isinstance(item, dict) and item.get("type") == "text"
                ]
                current_message = " ".join(text_parts)
            break

    if not current_message.strip():
        logger.info("conversational_gate_empty_message", routing="agent")
        return Command(
            update={"gate_classification": "substantive", "turn_intent": None},
            goto="agent",
        )

    # Resolve operational flag state up-front. When ``disabled`` the gate
    # uses the pre-020 prompt and never populates ``turn_intent``.
    graph_cfg = get_graph_config()
    flag_state = graph_cfg.turn_intent.flag_state
    lane_enabled = flag_state != "disabled"

    # Build the gate prompt with conversation history
    history_context = _format_history_for_gate(messages[:-1])  # Exclude current message
    gate_model = _resolve_gate_model()

    prompt_parts = [
        f"Recent conversation:\n{history_context}\n\n",
        f'Current user message: "{current_message}"\n\n',
    ]

    if lane_enabled:
        vocabulary = _resolve_akb_vocabulary(state, cap=graph_cfg.turn_intent.vocabulary_token_cap)
        if vocabulary:
            prompt_parts.append(
                "This deployment's internal vocabulary (context, not a match list — "
                "decide semantically whether the message references any of it):\n"
                f"{', '.join(vocabulary)}\n\n"
            )
        prompt_parts.append(
            "Classify this message. Populate BOTH `classification` (conversational "
            "| substantive) AND `lane` (one of the five lane labels)."
        )
    else:
        prompt_parts.append("Classify this message.")
        vocabulary = []

    prompt = "".join(prompt_parts)
    system_prompt = _resolve_gate_prompt(flag_state)

    gate_kwargs: dict[str, Any] = {}
    gate_effort = get_generation_config().gate_reasoning_effort
    if gate_effort:
        gate_kwargs["reasoning_effort"] = gate_effort

    try:
        result, gate_usage = await _get_gate_generator().generate_structured_with_usage(
            response_model=ConversationalGateResult,
            prompt=prompt,
            system_prompt=system_prompt,
            temperature=0.0,
            max_retries=1,
            model=gate_model,
            **gate_kwargs,
        )

        classification = result.classification
        confidence = result.confidence

        # --- Spec 022: cost tracking ---
        from ..cost_tracking import build_cost_entry, compute_llm_cost, infer_provider

        _gate_in = gate_usage.get("input_tokens", 0)
        _gate_out = gate_usage.get("output_tokens", 0)
        _gate_model_str = gate_model or get_generation_config().model
        _cost, _csrc = compute_llm_cost(_gate_model_str, _gate_in, _gate_out)
        _provider = infer_provider(_gate_model_str)
        _gate_cost_entry = build_cost_entry(
            provider=_provider,
            model=_gate_model_str,
            node_name="gate",
            input_tokens=_gate_in,
            output_tokens=_gate_out,
            cost_usd=_cost,
            cost_source=_csrc,
        )

        # Derive turn_intent only when the feature is active. Even in shadow
        # mode we compute and log it, so downstream observability has the
        # signal — the flag affects only injection into the agent prompt and
        # verifier enforcement (both live elsewhere).
        turn_intent: TurnIntent | None = None
        if lane_enabled:
            turn_intent = _apply_turn_intent_invariants(result)
            # On conversational turns the lane is forced to LLM_ONLY at the
            # state boundary regardless of what the classifier emitted.
            if classification == "conversational":
                turn_intent = {
                    **turn_intent,
                    "lane": "LLM_ONLY",
                    "internal_entity_evidence": [],
                    "external_signal_evidence": [],
                }

        attrs = {
            "gate.classification": classification,
            "gate.confidence": confidence,
            "gate.model": gate_model or "(primary)",
            "gate.message_preview": current_message[:80],
            "turn.flag_state": flag_state,
            "turn.vocabulary_token_count": sum(max(1, len(v.split())) for v in vocabulary),
        }
        if turn_intent is not None:
            attrs.update(
                {
                    "turn.lane_predicted": turn_intent["lane"],
                    "turn.classifier_confidence": turn_intent["lane_confidence"],
                    "turn.classifier_evidence_mismatch": turn_intent.get(
                        "evidence_mismatch", False
                    ),
                    "turn.classifier_confidence_below_floor": turn_intent.get(
                        "confidence_below_floor", False
                    ),
                }
            )

        add_node_attributes("conversational_gate", span=node_span, **attrs)

        if classification == "conversational" and confidence >= 0.7:
            logger.info(
                "conversational_gate_routed",
                classification=classification,
                confidence=confidence,
                target="direct_response",
                message_preview=current_message[:80],
                lane=(turn_intent or {}).get("lane"),
            )
            return Command(
                update={
                    "gate_classification": "conversational",
                    "turn_intent": turn_intent,
                    "_cost_entries": [_gate_cost_entry],
                },
                goto="direct_response",
            )

        logger.info(
            "conversational_gate_routed",
            classification=classification,
            confidence=confidence,
            target="agent",
            message_preview=current_message[:80],
            lane=(turn_intent or {}).get("lane"),
        )
        return Command(
            update={
                "gate_classification": "substantive",
                "turn_intent": turn_intent,
                "_cost_entries": [_gate_cost_entry],
            },
            goto="agent",
        )

    except Exception as exc:  # noqa: BLE001
        # Spec 020 day-1 shadow data showed 8% of substantive turns landed
        # here with ``turn_intent=None``. Capture the exception type + a
        # truncated message on the gate span AND on a synthetic turn_intent
        # so finalize can surface it on the turn-level span, making the
        # failure-mode distribution diagnosable from Phoenix alone.
        error_type = type(exc).__name__
        error_message = str(exc)[:200]
        logger.warning(
            "conversational_gate_fallback",
            error=error_message,
            error_type=error_type,
            routing="agent",
        )

        add_node_attributes(
            "conversational_gate",
            span=node_span,
            **{
                "gate.classification": "substantive",  # fallback routing
                "gate.model": gate_model or "(primary)",
                "gate.message_preview": current_message[:80],
                "gate.error_type": error_type,
                "gate.error_message": error_message,
                "turn.flag_state": flag_state,
            },
        )

        # Synthesize a minimal turn_intent with the error marker so finalize
        # and the rollout dashboards can count these turns without a second
        # Phoenix query. Lane is UNDETERMINED (no classification available),
        # confidence is 0.0, evidence lists empty. An ``error_type`` field
        # is added — not part of the TurnIntent TypedDict, so consumers
        # that don't know about it will ignore it.
        error_turn_intent: TurnIntent | dict[str, Any] | None = (
            {
                "lane": "UNDETERMINED",
                "lane_confidence": 0.0,
                "reasoning": f"classifier error: {error_type}",
                "internal_entity_evidence": [],
                "external_signal_evidence": [],
                "user_owned_info_missing": False,
                "evidence_mismatch": False,
                "confidence_below_floor": True,
                "error_type": error_type,
            }
            if lane_enabled
            else None
        )

        # Preserve today's behaviour on failure: route to agent, no lane
        # hint — the agent's existing prose guidance takes over.
        return Command(
            update={"gate_classification": "substantive", "turn_intent": error_turn_intent},
            goto="agent",
        )
