"""Parallel adaptive confidence/grounding judge.

Replaces the fragile ``<agent_metadata>`` regex tag with a typed,
LLM-judged verdict produced by a *separate* model running concurrently
with :mod:`finalize`.

Design constraints (decided in spec-017 follow-up review):

* **Adaptive** — a real LLM evaluates the answer + tool trace, not a
  heuristic.  Grounding judgment must reflect what was actually
  retrieved, not just whether *any* tool was called.
* **Native / type-safe** — uses the project's existing ``Instructor +
  LiteLLM`` ``generate_structured`` machinery to populate a Pydantic
  ``JudgeVerdict``.  No regex, no string slicing, no ``<agent_metadata>``
  tag in the main agent prompt.
* **Parallel** — fired from inside :mod:`finalize` via
  ``asyncio.gather`` alongside the deterministic fallback computation.
  Total user-perceived latency is bounded by the configured
  :attr:`JudgeConfig.timeout_ms`; on timeout / error finalize uses the
  deterministic value so the request never fails on judge failure.
* **Different provider preferred** — :attr:`JudgeConfig.model` defaults
  to ``vertex_ai/gemini-2.5-flash`` so an outage on the main agent's
  provider (Anthropic by default) doesn't kill scoring. Set
  ``GENERATION__JUDGE__MODEL=vertex_ai/gemini-2.5-pro`` to trade latency
  for calibration precision on high-stakes surfaces.

The judge sees:

* The user's query (last human turn, full text).
* The agent's final answer (flattened to plain text, metadata-stripped).
* A structured summary of every tool call in the turn:
  ``{name, status, result_chars, content_preview}`` with the preview
  capped at :attr:`JudgeConfig.max_chars_per_tool_result`.

The judge does NOT see the full system prompt, conversation history,
or the agent's intermediate "thinking" blocks.  Those are not relevant
to grounding judgment and would balloon the input cost.
"""

from __future__ import annotations

import json
from typing import Any, Literal

import structlog
from langchain_core.messages import BaseMessage, HumanMessage, ToolMessage
from pydantic import BaseModel, Field

from ...core.config import get_judge_config
from ...core.messages import (
    _AGENT_METADATA_RE,
    coerce_message_text,
    slice_current_turn_messages,
)
from ..state import CONFIDENCE_LEVELS, GROUNDING_LEVELS

logger = structlog.get_logger()


# ---------------------------------------------------------------------------
# Pydantic schema — populated by Instructor.with_structured_output equivalent
# ---------------------------------------------------------------------------


#: Confidence levels the judge may emit.  Mirrors the pre-spec-017
#: ``<agent_metadata>`` enum so downstream consumers (analytics,
#: dashboards, KPI gates) see the same vocabulary.
ConfidenceLevel = Literal["high", "medium", "low", "unknown", "not_applicable"]

#: Grounding levels the judge may emit.  ``not_applicable`` is the
#: correct value for pure conversational / creative replies where no
#: tools were called.
GroundingLevel = Literal["fully_grounded", "partial", "not_applicable"]


class JudgeVerdict(BaseModel):
    """Structured judge output.

    Always validated end-to-end by Pydantic via Instructor's retry loop,
    so callers can rely on the literal enums being exactly the supported
    values.  The reasoning string is hard-capped at 280 chars to keep
    Phoenix attribute storage cheap.
    """

    confidence: ConfidenceLevel = Field(
        description=(
            "Overall confidence in the answer's correctness. "
            "'high' = strongly supported by tool data; "
            "'medium' = supported but with gaps or ambiguity; "
            "'low' = thin support, partial answer, or speculative claims; "
            "'unknown' = insufficient information to judge; "
            "'not_applicable' = pure conversational / non-factual reply."
        ),
    )
    grounding: GroundingLevel = Field(
        description=(
            "Whether factual claims in the answer trace back to tool results. "
            "'fully_grounded' = every factual claim has a clear tool source; "
            "'partial' = some claims are grounded, others are filled from "
            "training knowledge or implied; "
            "'not_applicable' = no factual claims to ground "
            "(creative output, greeting, acknowledgment)."
        ),
    )
    reasoning: str = Field(
        max_length=280,
        description=(
            "One short sentence (<= 280 chars) explaining how you arrived "
            "at the confidence and grounding values. Cite the specific tool "
            "result IDs you relied on if grounding is partial."
        ),
    )


# Mirror of the Pydantic enums for runtime validation.  Pydantic Literal
# types aren't iterable at runtime so we keep an explicit tuple here.
_VALID_CONFIDENCE: tuple[str, ...] = CONFIDENCE_LEVELS
_VALID_GROUNDING: tuple[str, ...] = GROUNDING_LEVELS


# ---------------------------------------------------------------------------
# Prompt — kept short and stable so it's cheap to LLM-cache
# ---------------------------------------------------------------------------


_JUDGE_SYSTEM_PROMPT = """You are a calibration judge for a retrieval-augmented assistant.

Your sole job is to look at:

  1. The user's question.
  2. The assistant's final answer.
  3. The trace of tool calls the assistant made and what each tool returned.

…and produce a STRUCTURED verdict on (confidence, grounding, reasoning).

Calibration rules — follow them strictly:

- **confidence = high** ONLY when the answer is clearly supported by the
  tool results AND the answer is complete (addresses what the user asked).
- **confidence = medium** when the answer is mostly supported but has
  noticeable gaps, hedging, or ambiguity.
- **confidence = low** when the answer is thin, speculative, or relies
  on the assistant's training data instead of the retrieved evidence.
- **confidence = unknown** when you genuinely cannot tell from the trace
  (extremely rare — usually `low` is the better call).
- **confidence = not_applicable** for pure conversational replies
  (greetings, thanks, "what did you mean?") where there is nothing to
  judge confidence on.

- **grounding = fully_grounded** when every factual claim in the answer
  traces to a specific tool result.  The bar is "I can point to a tool
  result that backs each fact".
- **grounding = partial** when some claims are tool-supported and others
  are filled in from training knowledge / common sense / inference.
- **grounding = not_applicable** when there are no factual claims to
  ground (creative tasks, greetings, acknowledgments, "thanks", etc.).

Conservative bias:
  - If you are unsure between two adjacent levels, pick the LOWER one.
  - Confident calibration matters more than charitable scoring.

Reasoning field:
  - One sentence, <= 280 characters.
  - State WHY you chose those values, citing tool names or result content
    if grounding is partial.  Do not restate the question or the answer.
"""


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def _last_human_query(messages: list[BaseMessage]) -> str:
    """Return the last user-side text from ``messages``."""
    for msg in reversed(messages):
        if isinstance(msg, HumanMessage):
            return coerce_message_text(msg.content)
    return ""


def _summarise_tool_trace(
    messages: list[BaseMessage],
    *,
    max_results: int,
    max_chars_per_result: int,
) -> list[dict[str, Any]]:
    """Build a compact, judge-friendly trace of the tool round.

    Returned list has one entry per ``ToolMessage`` (chronological), each
    containing:

    * ``name`` — tool name, falls back to ``"unknown"``.
    * ``status`` — ``"ok"`` / ``"error"``.
    * ``result_chars`` — length of the (un-truncated) raw result text.
    * ``content_preview`` — first ``max_chars_per_result`` chars of the
      flattened content.  Long enough for the judge to verify claims.

    Callers MUST pre-slice ``messages`` to the current turn (via
    :func:`slice_current_turn_messages`); otherwise ToolMessages from
    prior turns in a persisted thread bleed into the trace and, with
    ``max_results`` truncation, the judge can end up seeing only stale
    results — producing the 018 "complete fabrication" misdiagnosis
    where the current turn's ``perplexity_search`` hit never reached the
    judge prompt.

    When over ``max_results``, keep the most recent — the judge cares
    about the final batch the agent used, not superseded early scouts.

    Zero-cost tools are filtered *before* the most-recent-N cap so they
    can't pose as evidence or displace a real retrieval under the cap.
    """
    # Lazy import — retrieval_graph transitively imports judge.
    from ..retrieval_graph import _NON_RETRIEVAL_TOOLS

    tool_msgs = [
        m
        for m in messages
        if isinstance(m, ToolMessage)
        and (getattr(m, "name", None) or "") not in _NON_RETRIEVAL_TOOLS
    ]
    if len(tool_msgs) > max_results:
        tool_msgs = tool_msgs[-max_results:]
    trace: list[dict[str, Any]] = []
    for msg in tool_msgs:
        raw = coerce_message_text(msg.content)
        status = "error" if getattr(msg, "status", None) == "error" else "ok"
        trace.append(
            {
                "name": getattr(msg, "name", None) or "unknown",
                "status": status,
                "result_chars": len(raw),
                "content_preview": raw[:max_chars_per_result],
            }
        )
    return trace


def _build_judge_prompt(
    *,
    query: str,
    answer: str,
    tool_trace: list[dict[str, Any]],
) -> str:
    """Render the user-side judge prompt.

    The system prompt holds the static calibration rules; this user
    message holds only the per-turn data so prompt-caching (when the
    judge model supports it) yields a stable prefix hit.
    """
    trace_blob = (
        json.dumps(tool_trace, ensure_ascii=False, indent=2)
        if tool_trace
        else "[]  // no tool calls were made on this turn"
    )
    return (
        "<user_question>\n"
        f"{query.strip() or '(empty)'}\n"
        "</user_question>\n\n"
        "<assistant_final_answer>\n"
        f"{answer.strip() or '(empty)'}\n"
        "</assistant_final_answer>\n\n"
        "<tool_trace>\n"
        f"{trace_blob}\n"
        "</tool_trace>\n\n"
        "Produce the structured verdict now."
    )


def _build_trimmed_prompt(
    *,
    messages: list[BaseMessage],
    query: str,
    answer: str,
    max_prompt_chars: int,
    max_tool_results: int,
    start_chars_per_result: int,
    min_chars_per_result: int,
) -> tuple[str, int, int]:
    """Return a judge prompt that fits inside ``max_prompt_chars``.

    Halves the per-tool-result preview length until the rendered prompt
    fits the budget or the preview cap drops below
    ``min_chars_per_result``. On overflow (i.e. even the minimum preview
    is too large), we return the smallest prompt we can build — callers
    decide whether to swap to ``fallback_model`` or give up. This keeps
    the expensive provider swap gated behind "we actually can't shrink
    any further", so the common heavy-turn case still gets scored by the
    primary judge.

    Returns ``(rendered_prompt, chars_per_result_used, prompt_char_len)``.
    """
    current = start_chars_per_result
    last_prompt = ""
    last_len = 0
    while True:
        tool_trace = _summarise_tool_trace(
            messages,
            max_results=max_tool_results,
            max_chars_per_result=current,
        )
        prompt = _build_judge_prompt(query=query, answer=answer, tool_trace=tool_trace)
        last_prompt = prompt
        last_len = len(prompt)
        if last_len <= max_prompt_chars:
            return prompt, current, last_len
        next_current = current // 2
        if next_current < min_chars_per_result:
            # Budget exhausted — caller decides whether to swap models.
            return last_prompt, current, last_len
        current = next_current


def _should_downgrade_simple_turn(
    *,
    tool_rounds: int,
    tool_output_metas: list[dict[str, Any]] | None,
    downgrade_enabled: bool,
    fallback_model: str,
    relevance_floor: float,
) -> bool:
    """Return True when the judge should use ``fallback_model`` for cost.

    The goal is to stop spending Pro-tier tokens on turns where the
    grounding verdict is essentially binary ("the one tool returned a
    strong hit") and a Flash-class judge gets to the same answer for a
    fraction of the cost.

    Conditions (all must hold):

    * :attr:`JudgeConfig.downgrade_on_simple_turns` is enabled.
    * A non-empty ``fallback_model`` is configured — otherwise the
      downgrade has no target and the flag is a no-op.
    * The turn completed in a single productive tool round
      (``tool_rounds == 1``).
    * Exactly one tool was executed in that round (multi-tool fan-out
      is *not* a simple turn — it usually means the agent hedged).
    * The tool finished with ``status == "success"`` and returned at
      least one row (``result_count >= 1``).
    * Its ``max_relevance_score`` is at or above
      :attr:`JudgeConfig.simple_turn_relevance_floor`. Below the floor
      the retrieved data is weak enough that the Pro judge's nuanced
      reasoning still earns its cost.

    Purely observational — never raises, silently returns ``False`` when
    input is missing or malformed.
    """
    if not downgrade_enabled or not fallback_model:
        return False
    if tool_rounds != 1:
        return False
    if not tool_output_metas:
        return False
    # Count only tools that actually executed this turn — a single-round
    # simple turn must have exactly one productive execution. ``empty`` /
    # ``error`` statuses are disqualifying because they indicate the
    # agent either got nothing back or needs to reason about a failure,
    # neither of which is the "Flash is plenty" regime.
    productive = [m for m in tool_output_metas if m.get("status") == "success"]
    if len(productive) != 1:
        return False
    meta = productive[0]
    result_count = int(meta.get("result_count", 0) or 0)
    if result_count < 1:
        return False
    relevance = float(meta.get("max_relevance_score", 0.0) or 0.0)
    return relevance >= relevance_floor


async def judge_response(
    *,
    messages: list[BaseMessage],
    final_answer: str,
    usage_out: dict[str, Any] | None = None,
    tool_rounds: int = 0,
    tool_output_metas: list[dict[str, Any]] | None = None,
    force_model: str | None = None,
) -> JudgeVerdict | None:
    """Run the parallel adaptive judge.

    Returns the validated :class:`JudgeVerdict`, or ``None`` if:

    * ``JudgeConfig.enabled`` is ``False``.
    * The judge call raises (LLM down, validation failure after retries,
      etc.) — caller falls back to the deterministic computation.

    Callers MUST wrap this in :func:`asyncio.wait_for` (or equivalent)
    using :attr:`JudgeConfig.timeout_ms` so a hung judge call cannot
    delay finalize indefinitely.

    **Prompt-budget policy (018 §5.1).** On heavy turns (web_search ×6,
    etc.) the raw tool trace overflows the judge model's effective
    context and the Pro judge can't respond inside
    :attr:`JudgeConfig.timeout_ms`. We now:

    1. Build the prompt at the configured ``max_chars_per_tool_result``.
    2. If it's over :attr:`JudgeConfig.max_prompt_chars`, halve the
       per-result cap until it fits (or we hit
       :attr:`JudgeConfig.overflow_min_chars_per_tool_result`).
    3. If it's *still* over budget and
       :attr:`JudgeConfig.fallback_model` is set, retry against the
       fallback model (e.g. a Flash-class model with a 1M context).
    4. Otherwise, behave exactly as before and surface the Pro call's
       failure to finalize so the deterministic fallback kicks in.

    **Simple-turn downgrade (018 §5.5).** Single-round, high-signal
    turns don't need Pro-tier calibration — the grounding decision is
    binary (one source, one clear match) and Flash-class models answer
    as accurately at a fraction of the cost. When
    :attr:`JudgeConfig.downgrade_on_simple_turns` is enabled and the
    current turn satisfies :func:`_should_downgrade_simple_turn`, the
    primary judge call goes to :attr:`JudgeConfig.fallback_model`
    directly. Overflow can still force the fallback; the two paths
    compose via ``usage_out["downgrade_reason"]`` so finalize can tell
    them apart in Phoenix.

    Args:
        messages: Full message history for the current graph invocation.
            Only the last human turn and tool messages are used.
        final_answer: The assistant's final answer text (already
            coerced to ``str`` and ``<agent_metadata>``-stripped).
        usage_out: Optional mutable dict; when provided, the judge writes
            ``{"input_tokens", "output_tokens", "total_tokens"}`` into it
            on success. Used by :mod:`finalize` to surface judge cost as
            Phoenix span attributes without changing the return type.
            The dict is **not** cleared on failure — callers should pass
            a fresh dict per call. On success the dict also carries
            ``model_used`` (LiteLLM id of the model that answered),
            ``trimmed`` (``"true"`` when the prompt was shrunk below
            ``max_chars_per_tool_result``), and ``downgrade_reason``
            (``"simple_turn"``, ``"overflow"``, or ``""``).
        tool_rounds: Number of productive tool rounds on this turn.
            Used by :func:`_should_downgrade_simple_turn` to pick the
            cheap judge model on trivial retrieval turns (018 §5.5).
            Defaults to ``0`` so existing callers that don't supply it
            keep the pre-§5.5 routing behaviour.
        tool_output_metas: Append-only metas from ``tool_node`` (as
            stored in :class:`RetrievalState`). Carries per-tool
            ``status`` / ``result_count`` / ``max_relevance_score`` so
            the downgrade heuristic can distinguish "single strong hit"
            from "single weak hit that still needs Pro reasoning".
    """
    cfg = get_judge_config()
    if not cfg.enabled:
        return None

    # Strip any legacy <agent_metadata> tag so the judge sees only the
    # user-facing answer.  Cheap defensive op even though the new agent
    # prompt no longer emits the tag.
    answer = _AGENT_METADATA_RE.sub("", final_answer or "")

    if not answer.strip():
        # Nothing to judge — caller will use deterministic "unknown".
        logger.debug("judge_skipped_empty_answer")
        return None

    query = _last_human_query(messages)

    # Scope every downstream read to the *current turn* only. The
    # LangGraph checkpointer hands us the accumulated thread history,
    # which on follow-up turns includes ToolMessages from prior
    # question/answer rounds. Feeding those to the judge (plus
    # ``max_tool_results`` truncation) caused the 018 regression where
    # the judge saw only stale tool output and declared a correctly
    # grounded answer to be a "complete fabrication".
    turn_messages = slice_current_turn_messages(messages)

    start_chars = cfg.max_chars_per_tool_result
    user_prompt, chars_used, prompt_chars = _build_trimmed_prompt(
        messages=turn_messages,
        query=query,
        answer=answer,
        max_prompt_chars=cfg.max_prompt_chars,
        max_tool_results=cfg.max_tool_results,
        start_chars_per_result=start_chars,
        min_chars_per_result=cfg.overflow_min_chars_per_tool_result,
    )
    trimmed = chars_used < start_chars
    overflow = prompt_chars > cfg.max_prompt_chars

    # Rebuild a compact tool_trace counter purely for logging (the prompt
    # itself has already been rendered with whichever per-result cap we
    # settled on above).
    tool_trace = _summarise_tool_trace(
        turn_messages,
        max_results=cfg.max_tool_results,
        max_chars_per_result=chars_used,
    )

    if overflow and not cfg.fallback_model:
        logger.warning(
            "judge_prompt_overflow_no_fallback",
            judge_model=cfg.model,
            prompt_chars=prompt_chars,
            max_prompt_chars=cfg.max_prompt_chars,
            tool_results_count=len(tool_trace),
        )

    primary_model = cfg.model
    fallback_model = cfg.fallback_model or ""

    # Downgrade policy composes overflow (forced) and simple-turn
    # (opportunistic). Overflow wins when both are true because the
    # primary model literally can't process the prompt — the cost
    # heuristic is irrelevant.
    simple_turn = _should_downgrade_simple_turn(
        tool_rounds=tool_rounds,
        tool_output_metas=tool_output_metas,
        downgrade_enabled=cfg.downgrade_on_simple_turns,
        fallback_model=fallback_model,
        relevance_floor=cfg.simple_turn_relevance_floor,
    )
    if force_model:
        # Caller (finalize) is retrying after a primary-model timeout.
        # Skip the overflow / simple-turn heuristics — they already ran
        # on the primary attempt; we just want to land *some* verdict.
        model_to_use = force_model
        downgrade_reason = "forced_by_caller"
    elif overflow and fallback_model:
        model_to_use = fallback_model
        downgrade_reason = "overflow"
    elif simple_turn:
        model_to_use = fallback_model
        downgrade_reason = "simple_turn"
    else:
        model_to_use = primary_model
        downgrade_reason = ""

    # Lazy-imported to avoid a circular import at module load time.
    from ...api.dependencies import get_llm_generator

    llm = get_llm_generator()

    # Prefer the usage-capturing variant so finalize can surface judge
    # token counts as span attributes. Detection uses the **class-level**
    # attribute, not the instance: AsyncMock auto-synthesises any
    # instance attribute, so an instance-level ``hasattr`` check always
    # returns True and breaks tests that only stub ``generate_structured``.
    # Checking the type excludes those auto-synthesised attributes.
    _has_usage_variant = getattr(type(llm), "generate_structured_with_usage", None) is not None

    async def _call(model: str) -> tuple[JudgeVerdict, dict[str, int] | None]:
        if _has_usage_variant:
            verdict_local, usage_local = await llm.generate_structured_with_usage(
                response_model=JudgeVerdict,
                prompt=user_prompt,
                system_prompt=_JUDGE_SYSTEM_PROMPT,
                temperature=cfg.temperature,
                max_retries=2,
                model=model,
            )
            return verdict_local, usage_local
        verdict_local = await llm.generate_structured(
            response_model=JudgeVerdict,
            prompt=user_prompt,
            system_prompt=_JUDGE_SYSTEM_PROMPT,
            temperature=cfg.temperature,
            max_retries=2,
            model=model,
        )
        return verdict_local, None

    try:
        verdict, usage = await _call(model_to_use)
        model_used = model_to_use
    except Exception:  # noqa: BLE001 - judge failures must never break finalize
        # Primary failure + fallback available → one more shot. We only
        # retry in the "we started on primary and a fallback exists" branch
        # to avoid hammering a known-broken fallback provider.
        if model_to_use == primary_model and fallback_model:
            try:
                verdict, usage = await _call(fallback_model)
                model_used = fallback_model
                logger.info(
                    "judge_primary_failed_fallback_success",
                    primary_model=primary_model,
                    fallback_model=fallback_model,
                    prompt_chars=prompt_chars,
                )
            except Exception:  # noqa: BLE001
                logger.warning(
                    "judge_call_failed",
                    judge_model=primary_model,
                    fallback_model=fallback_model,
                    tool_results_count=len(tool_trace),
                    prompt_chars=prompt_chars,
                    exc_info=True,
                )
                return None
        else:
            logger.warning(
                "judge_call_failed",
                judge_model=model_to_use,
                tool_results_count=len(tool_trace),
                prompt_chars=prompt_chars,
                exc_info=True,
            )
            return None

    if usage is not None and usage_out is not None:
        usage_out.update(usage)
    if usage_out is not None:
        usage_out["model_used"] = model_used
        usage_out["trimmed"] = "true" if trimmed else "false"
        # 018 §5.5 — surface *why* the fallback fired ("overflow" vs
        # "simple_turn") so finalize can emit it as a Phoenix attribute
        # without re-deriving the decision.
        usage_out["downgrade_reason"] = downgrade_reason

        # Spec 022: attach cost so finalize can build a judge CostEntry
        from ..cost_tracking import compute_llm_cost

        _j_in = usage_out.get("input_tokens", 0)
        _j_out = usage_out.get("output_tokens", 0)
        _j_cost, _j_csrc = compute_llm_cost(model_used, _j_in, _j_out)
        usage_out["cost_usd"] = _j_cost
        usage_out["cost_source"] = _j_csrc

    # Defence-in-depth — Pydantic should already enforce the literal
    # enums via Instructor, but a misbehaving provider could still slip
    # through.  Reject anything outside the canonical vocabulary.
    if verdict.confidence not in _VALID_CONFIDENCE:
        logger.warning(
            "judge_invalid_confidence",
            received=verdict.confidence,
            valid=_VALID_CONFIDENCE,
        )
        return None
    if verdict.grounding not in _VALID_GROUNDING:
        logger.warning(
            "judge_invalid_grounding",
            received=verdict.grounding,
            valid=_VALID_GROUNDING,
        )
        return None

    logger.info(
        "judge_complete",
        judge_model=cfg.model,
        model_used=model_used,
        trimmed=trimmed,
        downgrade_reason=downgrade_reason,
        tool_rounds=tool_rounds,
        prompt_chars=prompt_chars,
        confidence=verdict.confidence,
        grounding=verdict.grounding,
        tool_results_count=len(tool_trace),
        had_tools=bool(tool_trace),
    )
    return verdict


__all__ = [
    "ConfidenceLevel",
    "GroundingLevel",
    "JudgeVerdict",
    "_should_downgrade_simple_turn",
    "judge_response",
]
