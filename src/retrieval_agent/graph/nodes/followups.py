"""Parallel follow-up-suggestions generator.

Replaces the earlier ``suggest_followups`` *tool* with a typed,
off-path LLM call fired from inside :mod:`finalize` alongside the
parallel judge. The generator reads the user's question, the final
answer, and a capped tool trace, and returns 2-3 short follow-up
questions. The FE reads the result off ``PublicState.suggested_followups``
on the final ``STATE_SNAPSHOT`` event (no tool-call event involved).

Why a parallel LLM call instead of a tool:

* A tool call forced every substantive turn to pay for an extra round
  trip through the agent model (Sonnet-class) plus a ToolNode hop — the
  generator is a cheap summarisation task that has no business running
  on the main agent.
* The tool's JSON return value polluted the finalize / judge /
  distillation paths as if it were retrieval evidence.
* Skip semantics for "don't suggest on clarification / greeting /
  errors" had to live in the main agent's system prompt, relying on
  LLM compliance. Here they are typed state-field gates enforced
  deterministically.

Design constraints (mirror of :mod:`judge`):

* **Native / type-safe** — uses the project's ``Instructor + LiteLLM``
  ``generate_structured`` machinery to populate a Pydantic
  :class:`FollowupSuggestions`. No regex, no JSON hand-parsing.
* **Parallel** — dispatched from :mod:`finalize` via
  ``asyncio.create_task`` concurrently with the judge; total finalize
  wall-clock stays bounded by whichever finishes last, capped by
  :attr:`FollowupsConfig.timeout_ms`.
* **Cheap model** — Flash/Haiku-class default. Suggestions are a
  summarisation task, not a reasoning one.
* **Graceful degradation** — on timeout / exception / validation
  failure the caller sees ``None`` and writes an empty list into state.
"""

from __future__ import annotations

from typing import Any

import structlog
from langchain_core.messages import BaseMessage
from pydantic import BaseModel, Field, field_validator

from ...core.config import get_followups_config
from ...core.messages import slice_current_turn_messages
from .judge import _last_human_query, _summarise_tool_trace

logger = structlog.get_logger()


# ---------------------------------------------------------------------------
# FE contract — fixed, not configurable.
#
# These constants mirror the AG-UI wire contract documented at
# ``docs/contracts/agent-ui-suggested-followups.md``. They are
# deliberately NOT exposed as config knobs: the Pydantic schema below
# (which Instructor validates the LLM output against) would still
# reject values outside these bounds even if config widened them,
# producing silent ValidationError retries and empty suggestions.
# Changing the UX contract is a code change, not a yaml tweak.
# ---------------------------------------------------------------------------

_MIN_SUGGESTIONS = 2
_MAX_SUGGESTIONS = 3
_MAX_CHARS_PER_SUGGESTION = 200


# ---------------------------------------------------------------------------
# Pydantic schema
# ---------------------------------------------------------------------------


class FollowupSuggestions(BaseModel):
    """Structured generator output.

    The schema count bounds and the per-item length limit are fixed FE
    contract (see the ``_MIN_SUGGESTIONS`` / ``_MAX_SUGGESTIONS`` /
    ``_MAX_CHARS_PER_SUGGESTION`` constants above). Callers receive a
    validated list or ``None`` — nothing downstream has to re-validate.
    """

    suggestions: list[str] = Field(
        min_length=_MIN_SUGGESTIONS,
        max_length=_MAX_SUGGESTIONS,
        description=(
            "2-3 short, specific follow-up questions the user is likely "
            "to want next. Plain text only — no markdown, emojis, "
            "quotes, or numbering. Each question <= 200 chars."
        ),
    )

    @field_validator("suggestions")
    @classmethod
    def _enforce_per_item_length(cls, v: list[str]) -> list[str]:
        # ``Field(min_length/max_length)`` only bounds the list size; per-
        # item length lives here so a misbehaving provider surfaces a
        # real ValidationError instead of the FE getting a 2000-char chip.
        for i, s in enumerate(v):
            if len(s) > _MAX_CHARS_PER_SUGGESTION:
                raise ValueError(
                    f"suggestion[{i}] is {len(s)} chars; max is {_MAX_CHARS_PER_SUGGESTION}",
                )
        return v


# ---------------------------------------------------------------------------
# Prompts — short, stable, LLM-cache friendly
# ---------------------------------------------------------------------------


_FOLLOWUPS_SYSTEM_PROMPT = """You generate end-of-turn follow-up questions for a retrieval-augmented assistant.

Inputs:

  1. The user's question.
  2. The assistant's final answer.
  3. A trace of the tool calls the assistant made and what each returned.

Output: 2-3 short, specific follow-up questions the user is likely to
want to ask next. Plain question text only — no markdown, no emojis,
no quotes, no numbering, no leading "Q:" or "1.".

Rules:

- Each question must be a single sentence and <= 200 characters.
- Questions must be forward-looking: natural drill-downs, comparisons,
  or next-step asks that build on what was just answered.
- Ground suggestions in the answer and the tool trace when possible.
  Do not invent entities the answer did not mention.
- Do NOT rephrase the user's original question.
- Do NOT suggest a question the final answer already fully answers.
- If the final answer hedged on a point, a clarifying follow-up on
  that point is a good suggestion.
- Prefer concrete, entity-specific questions ("What is X's revenue in
  2024?") over generic ones ("Tell me more.").

Produce the structured list now.
"""


def _build_followups_prompt(
    *,
    query: str,
    answer: str,
    tool_trace: list[dict[str, Any]],
) -> str:
    """Render the user-side follow-ups prompt.

    Static calibration lives in the system prompt; this user message
    carries only the per-turn data so prompt caching (when supported by
    the generator model) yields a stable prefix hit across turns.
    """
    import json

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
        "Produce the 2-3 follow-up questions now."
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


async def generate_followups(
    *,
    messages: list[BaseMessage],
    final_answer: str,
    usage_out: dict[str, Any] | None = None,
) -> list[str] | None:
    """Run the parallel follow-up-suggestions generator.

    Returns a validated list of 2-3 suggestion strings, or ``None`` if:

    * :attr:`FollowupsConfig.enabled` is ``False``.
    * The generator call raises (LLM down, validation failure after
      retries, etc.) — caller writes an empty list into state.

    Callers MUST wrap this in :func:`asyncio.wait_for` (or equivalent)
    using :attr:`FollowupsConfig.timeout_ms`. See :mod:`finalize` for
    the canonical dispatch pattern (it runs in parallel with
    :func:`judge_response`).

    Args:
        messages: Full message history for the current graph invocation.
            Sliced to the current turn before building the tool trace so
            stale tool output from prior turns never leaks into the
            generator prompt.
        final_answer: The assistant's final answer text (already
            flattened to ``str``). The generator grounds suggestions in
            this plus the tool trace.
        usage_out: Optional mutable dict — on success populated with
            ``{"input_tokens", "output_tokens", "total_tokens",
            "model_used", "trimmed"}`` so finalize can emit token cost
            as a Phoenix span attribute. Left untouched on failure.

    Returns:
        List of 2-3 validated suggestion strings, or ``None`` when the
        generator is disabled / fails / overflows without a fallback.
    """
    cfg = get_followups_config()
    if not cfg.enabled:
        return None

    if not (final_answer or "").strip():
        logger.debug("followups_skipped_empty_answer")
        return None

    query = _last_human_query(messages)

    # Scope to the current turn only — same reasoning as the judge:
    # on a follow-up turn of a persisted thread, the checkpointer hands
    # us the whole thread history, and feeding stale tool output to the
    # generator would produce suggestions grounded in the wrong round.
    turn_messages = slice_current_turn_messages(messages)

    user_prompt, chars_used, prompt_chars = _build_trimmed_prompt(
        messages=turn_messages,
        query=query,
        answer=final_answer,
        max_prompt_chars=cfg.max_prompt_chars,
        max_tool_results=cfg.max_tool_results,
        start_chars_per_result=cfg.max_chars_per_tool_result,
        min_chars_per_result=cfg.overflow_min_chars_per_tool_result,
    )
    trimmed = chars_used < cfg.max_chars_per_tool_result
    overflow = prompt_chars > cfg.max_prompt_chars

    if overflow and not cfg.fallback_model:
        logger.warning(
            "followups_prompt_overflow_no_fallback",
            model=cfg.model,
            prompt_chars=prompt_chars,
            max_prompt_chars=cfg.max_prompt_chars,
        )
        return None

    model_to_use = cfg.fallback_model if (overflow and cfg.fallback_model) else cfg.model

    # Lazy-imported to avoid a circular import at module load time
    # (``retrieval_graph`` → ``nodes.followups`` → ``api.dependencies``
    # → ... → ``retrieval_graph``).
    from ...api.dependencies import get_llm_generator

    llm = get_llm_generator()

    _has_usage_variant = getattr(type(llm), "generate_structured_with_usage", None) is not None

    async def _call(model: str) -> tuple[FollowupSuggestions, dict[str, int] | None]:
        if _has_usage_variant:
            result_local, usage_local = await llm.generate_structured_with_usage(
                response_model=FollowupSuggestions,
                prompt=user_prompt,
                system_prompt=_FOLLOWUPS_SYSTEM_PROMPT,
                temperature=cfg.temperature,
                max_retries=2,
                model=model,
            )
            return result_local, usage_local
        result_local = await llm.generate_structured(
            response_model=FollowupSuggestions,
            prompt=user_prompt,
            system_prompt=_FOLLOWUPS_SYSTEM_PROMPT,
            temperature=cfg.temperature,
            max_retries=2,
            model=model,
        )
        return result_local, None

    try:
        result, usage = await _call(model_to_use)
        model_used = model_to_use
    except Exception:  # noqa: BLE001 — generator failures must never break finalize
        if model_to_use == cfg.model and cfg.fallback_model:
            try:
                result, usage = await _call(cfg.fallback_model)
                model_used = cfg.fallback_model
                logger.info(
                    "followups_primary_failed_fallback_success",
                    primary_model=cfg.model,
                    fallback_model=cfg.fallback_model,
                )
            except Exception:  # noqa: BLE001
                logger.warning(
                    "followups_call_failed",
                    model=cfg.model,
                    fallback_model=cfg.fallback_model,
                    prompt_chars=prompt_chars,
                    exc_info=True,
                )
                return None
        else:
            logger.warning(
                "followups_call_failed",
                model=model_to_use,
                prompt_chars=prompt_chars,
                exc_info=True,
            )
            return None

    if usage is not None and usage_out is not None:
        usage_out.update(usage)
    if usage_out is not None:
        usage_out["model_used"] = model_used
        usage_out["trimmed"] = "true" if trimmed else "false"

    # Defensive trim/strip — schema enforces the hard bound, but whitespace
    # is cheap to clean up before writing to state.
    suggestions = [s.strip()[:_MAX_CHARS_PER_SUGGESTION] for s in result.suggestions]

    logger.info(
        "followups_complete",
        model=cfg.model,
        model_used=model_used,
        trimmed=trimmed,
        prompt_chars=prompt_chars,
        count=len(suggestions),
    )
    return suggestions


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
    """Shrink-to-fit followups prompt.

    Mirrors :func:`judge._build_trimmed_prompt` but binds
    :func:`_build_followups_prompt` as the renderer. We don't share the
    judge helper because it hard-codes its own renderer; this is small
    enough that duplication is cheaper than the parametrisation it would
    take to factor the loop out.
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
        prompt = _build_followups_prompt(
            query=query,
            answer=answer,
            tool_trace=tool_trace,
        )
        last_prompt = prompt
        last_len = len(prompt)
        if last_len <= max_prompt_chars:
            return prompt, current, last_len
        next_current = current // 2
        if next_current < min_chars_per_result:
            return last_prompt, current, last_len
        current = next_current


__all__ = [
    "FollowupSuggestions",
    "generate_followups",
]
