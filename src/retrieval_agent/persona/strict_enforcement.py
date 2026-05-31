"""Deterministic post-stream enforcement for strict-output personas.

When a user-authored persona uses restrictive language to cap the
answer to a fixed shape (``"ANSWER ONLY YES OR NO"``, ``"Y/N"``,
``"just say yes or no"``, etc.), the LRA-side prompt-engineering layer
in ``graph/nodes/agent.py`` (``_build_user_persona_instruction`` +
``<output_style>`` cross-reference + ``<tool_policy>`` security
boundary, see AI-595) raises strict-compliance probability into the
85-95% range — but the LLM is stochastic and the remaining 5-15% of
turns leak through with extra prose, an off-shape one-word answer to a
WH-question, etc.

This module closes the gap deterministically. The flow is:

1. ``is_strict_persona(template_prompt)`` — fast regex on the
   user-authored persona text decides whether server-side enforcement
   is in scope for this turn. Designed to be conservative: only
   matches canonical YES/NO patterns that the AI-595 prompt
   engineering already targets. A persona like *"Be terse"* or
   *"Focus on security"* falls through unchanged.

2. If in scope, the model still generates its full final answer
   (tools fire normally, ``<agent_metadata>`` envelope is emitted,
   judge sees the original text). The API-surface code (``copilot.py``
   for SSE, ``query.py`` for REST) then calls
   ``clamp_final_answer(answer, template_prompt, question)`` to
   reduce the visible text to one of:

   - ``"YES"`` (when the model's text is affirmative)
   - ``"NO"`` (when the model's text is negative)
   - ``"I cannot answer with only yes or no because <reason>."``
     (when the question is not yes/no-shaped or the model could not
     commit)

3. The clamped text replaces the body of the persisted ``AIMessage``
   in ``finalize.py`` so subsequent turns see a coherent history
   (matches what the user saw on screen).

Classification is two-tier:

- **Tier 1** (``_classify_regex``): deterministic head-of-text scan
  for affirmation / negation / escape signals. Handles ~80% of cases
  in <1ms.
- **Tier 2** (``_classify_llm``): when Tier 1 returns ``AMBIGUOUS``
  (e.g. the model emitted ``"Copenhagen."`` to a "Where?" question),
  fall back to a single Haiku structured-output call that maps the
  text to the (verdict, reason) pair. ~200ms, ~$0.0001/turn.

The whole module is gated behind
``infra.yaml: persona.strict_enforcement.enabled`` (default ``true``).
Disabling the flag turns clamping into a no-op without code changes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

import structlog
from pydantic import BaseModel, Field

logger = structlog.get_logger()


StrictVerdict = Literal["YES", "NO", "ESCAPE"]


# ---------------------------------------------------------------------------
# Persona-pattern detection
# ---------------------------------------------------------------------------

# Patterns chosen to mirror what the AI-595 ``_build_user_persona_instruction``
# wrapper's OUTPUT-BUDGET INVARIANT already targets. Conservative on purpose:
# we only enable strict enforcement when the persona is unambiguously a
# YES/NO oracle. Ambiguous "be brief" / "keep it short" personas are NOT
# treated as strict — those users still benefit from prompt-engineering
# compliance but don't get the deterministic clamp (which is risky to
# apply when the contract is fuzzy).

# Sub-pattern for the "yes-or-no" / "yes/no" / "y/n" shape. Tolerates
# arbitrary whitespace around the connector so all of these match:
#   "yes or no", "YES OR NO", "yes/no", "Yes / No", "Y/N", "y / n"
_YES_NO_RE = r"(?:yes\s*(?:or|/)\s*no|y\s*/\s*n)"

_STRICT_PATTERNS: tuple[re.Pattern[str], ...] = (
    # "answer only YES or NO", "ANSWER ONLY YES/NO", "answer only with YES/NO"
    re.compile(rf"\banswer\s+only\s+(?:with\s+)?{_YES_NO_RE}\b", re.IGNORECASE),
    # "only YES or NO" / "only YES/NO" (no leading "answer")
    re.compile(rf"\bonly\s+(?:say\s+|reply\s+(?:with\s+)?)?{_YES_NO_RE}\b", re.IGNORECASE),
    # "just YES or NO", "just say yes or no", "just reply with yes/no"
    re.compile(rf"\bjust\s+(?:say\s+|reply\s+(?:with\s+)?)?{_YES_NO_RE}\b", re.IGNORECASE),
    # "respond with only YES/NO", "reply with only yes or no"
    re.compile(rf"\b(?:respond|reply)\s+with\s+only\s+{_YES_NO_RE}\b", re.IGNORECASE),
    # Bare "Y/N" persona (popular shorthand). Word-bounded so it
    # doesn't fire on "Y/N comparison" prose.
    re.compile(r"(?:^|\n)\s*(?:y\s*/\s*n)\s*(?:$|\n|\.|,)", re.IGNORECASE | re.MULTILINE),
    # "yes or no only" / "yes/no only" (suffix variant)
    re.compile(rf"\b{_YES_NO_RE}\s+only\b", re.IGNORECASE),
    # "never explain" alongside any yes-or-no mention — this is a
    # strong dual signal even when "only" isn't present.
    re.compile(rf"\bnever\s+explain\b.*\b{_YES_NO_RE}\b", re.IGNORECASE | re.DOTALL),
    re.compile(rf"\b{_YES_NO_RE}\b.*\bnever\s+explain\b", re.IGNORECASE | re.DOTALL),
)


def is_strict_persona(template_prompt: str) -> bool:
    """Return True when the persona text mandates a YES/NO output shape.

    Conservative by design: matches only canonical strict patterns the
    AI-595 prompt engineering already targets. Designed to NEVER false-
    positive on personas like *"Focus on security vulnerabilities"* or
    *"Be a pirate, say YARR"* — those are not output-shape contracts.

    Args:
        template_prompt: The user-authored persona text (the same string
            that flows through ``forwarded_props.template_prompt`` →
            ``user_context.template_prompt`` → the agent's
            ``<user_persona>`` block).

    Returns:
        True if any canonical strict pattern matches anywhere in the
        text. False on empty / whitespace input.
    """
    if not template_prompt or not template_prompt.strip():
        return False
    return any(pat.search(template_prompt) for pat in _STRICT_PATTERNS)


# ---------------------------------------------------------------------------
# Tier 1 — regex classification of the model's final answer
# ---------------------------------------------------------------------------

# Affirmation / negation lexemes. We only scan the FIRST clause (up to
# the first sentence terminator or 60 chars, whichever comes first) so
# a "No, but yes in some cases…" answer doesn't get flipped by a stray
# "yes" later in the text.

_HEAD_CHARS = 60

_AFFIRM_RE = re.compile(
    r"^\s*(?:yes|yep|yeah|yup|affirmative|true|correct|right|indeed)\b",
    re.IGNORECASE,
)
_NEGATE_RE = re.compile(
    r"^\s*(?:no|nope|nah|negative|false|incorrect|wrong)\b",
    re.IGNORECASE,
)
_ESCAPE_HEAD_RE = re.compile(
    # The canonical AI-595 escape-sentence opener.
    r"^\s*i\s+(?:cannot|can't|can\s+not)\s+answer\b",
    re.IGNORECASE,
)
_ESCAPE_HEDGE_RE = re.compile(
    # Common "model can't commit" hedges that should map to ESCAPE.
    r"^\s*(?:it\s+depends|that\s+depends|depends\b|"
    r"unknown\b|unclear\b|i\s+don't\s+know\b|i\s+do\s+not\s+know\b|"
    r"it's\s+complicated|that's\s+complicated)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class _RegexClassification:
    verdict: Literal["YES", "NO", "ESCAPE", "AMBIGUOUS"]
    reason: str = ""


def _classify_regex(text: str) -> _RegexClassification:
    """Tier-1 deterministic classification of the model's final text.

    Returns ``AMBIGUOUS`` when no head-of-text pattern matches — caller
    falls back to the LLM tier for those.
    """
    if not text or not text.strip():
        return _RegexClassification(verdict="ESCAPE", reason="the model returned an empty answer")

    head = text.lstrip()[:_HEAD_CHARS]

    if _ESCAPE_HEAD_RE.match(head):
        return _RegexClassification(verdict="ESCAPE", reason=_extract_escape_reason(text))
    if _ESCAPE_HEDGE_RE.match(head):
        return _RegexClassification(verdict="ESCAPE", reason=_extract_escape_reason(text))
    # Order matters: check NEGATE before AFFIRM because "Not yes" would
    # match _AFFIRM_RE on "yes" without strict head anchoring.
    # Both regexes anchor at start, so this only matters for ties.
    if _NEGATE_RE.match(head):
        return _RegexClassification(verdict="NO")
    if _AFFIRM_RE.match(head):
        return _RegexClassification(verdict="YES")
    return _RegexClassification(verdict="AMBIGUOUS")


def _extract_escape_reason(text: str) -> str:
    """Pull a short reason out of the model's escape sentence, if any.

    The canonical shape is:
        "I cannot answer with only yes or no because <REASON>."
    We extract the part after "because" up to the first sentence
    terminator. Falls back to a generic phrase when the reason is
    absent or too long.
    """
    if not text:
        return ""
    match = re.search(
        r"because\s+(?P<reason>[^.!?\n]+)",
        text,
        re.IGNORECASE,
    )
    if match:
        reason = match.group("reason").strip().rstrip(",")
        if 0 < len(reason) <= 200:
            return reason
    return ""


# ---------------------------------------------------------------------------
# Tier 2 — Haiku structured-output classification
# ---------------------------------------------------------------------------


class _AnswerClassification(BaseModel):
    """Schema for the Haiku-tier classifier output."""

    verdict: Literal["YES", "NO", "ESCAPE"] = Field(
        ...,
        description=(
            "YES if the answer text is affirmative, NO if negative, "
            "ESCAPE if the answer cannot be reduced to YES/NO (because "
            "the question is not yes/no-shaped, the answer hedges, or "
            "the answer admits uncertainty)."
        ),
    )
    reason: str = Field(
        default="",
        description=(
            "When verdict is ESCAPE, a single short clause (≤ 120 chars, "
            "no trailing period) explaining WHY a yes/no answer is "
            "impossible. Empty when verdict is YES or NO."
        ),
        max_length=200,
    )


_CLASSIFIER_SYSTEM_PROMPT = """You classify a model's free-text answer into one of three buckets so a server-side enforcement layer can render a persona-compliant reply.

The user has activated a persona that requires the visible reply to be exactly one of:
- "YES" or "NO" (when the question is yes/no-shaped)
- "I cannot answer with only yes or no because <short reason>" (otherwise)

Your job is to read the original question and the model's full answer, then output a structured verdict so the enforcement layer knows what to render.

Rules:
- Verdict YES: the model's answer is unambiguously affirmative.
- Verdict NO: the model's answer is unambiguously negative.
- Verdict ESCAPE: any of the following — the original question is not yes/no shaped (e.g. "Where is X?", "What is Y?", "Who manages Z?"); the model hedged ("it depends", "depends on context"); the model could not commit; the model's answer is a non-yes/no token like a name, place, number, or list. In all ESCAPE cases, fill the `reason` field with a short clause that completes the sentence "I cannot answer with only yes or no because ...".

If the model's text mentions both a yes-leaning and a no-leaning signal (e.g. "Yes for X, no for Y"), choose ESCAPE with reason "the answer differs depending on context".

Be deterministic. If you are uncertain whether an answer is YES or NO, choose ESCAPE — never guess."""


def _build_classifier_prompt(question: str, answer: str) -> str:
    """Render the user-message body for the Haiku classifier.

    Truncated lengths keep the call cheap; long answers are common when
    the model leaks past the persona, but the verdict signal is always
    in the first 1-2 sentences.
    """
    q = (question or "(no question provided)").strip()[:400]
    a = (answer or "").strip()[:1500]
    return (
        f"<question>\n{q}\n</question>\n\n"
        f"<model_answer>\n{a}\n</model_answer>\n\n"
        "Classify the model_answer per the rules above."
    )


async def _classify_llm(
    answer: str,
    question: str,
) -> _RegexClassification:
    """Tier-2 fallback: use a single Haiku structured-output call.

    Honours ``persona.strict_enforcement.llm_classifier_fallback_enabled``:
    when the flag is off, ambiguous answers downgrade to ESCAPE with a
    generic reason instead of incurring the extra Haiku call.

    Failures (rate limit, network, schema validation) downgrade to
    ESCAPE with a generic reason rather than raising — the API
    surface should never fail a turn over a classifier hiccup.
    """
    # Imported here to avoid a top-level import cycle through
    # ``api.dependencies`` → graph wiring during module import.
    from ..api.dependencies import get_llm_generator
    from ..core.config import get_generation_config, get_persona_config

    if not get_persona_config().strict_enforcement.llm_classifier_fallback_enabled:
        return _RegexClassification(
            verdict="ESCAPE",
            reason="the question requires more than a yes-or-no answer",
        )

    try:
        generator = get_llm_generator()
        gate_model = get_generation_config().gate_model or None
        result = await generator.generate_structured(
            response_model=_AnswerClassification,
            prompt=_build_classifier_prompt(question, answer),
            system_prompt=_CLASSIFIER_SYSTEM_PROMPT,
            temperature=0.0,
            max_tokens=200,
            model=gate_model,
        )
        reason = result.reason.strip().rstrip(".") if result.reason else ""
        return _RegexClassification(verdict=result.verdict, reason=reason)
    except Exception as exc:  # noqa: BLE001 — classifier failure is non-fatal
        logger.warning(
            "strict_enforcement_classifier_fallback_failed",
            error=str(exc)[:200],
            error_type=type(exc).__name__,
        )
        return _RegexClassification(
            verdict="ESCAPE",
            reason="the classifier could not categorise the model's reply",
        )


# ---------------------------------------------------------------------------
# Public classification + render API
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ClassifiedAnswer:
    """Result of ``classify_answer``: verdict + reason + tier used."""

    verdict: StrictVerdict
    reason: str
    classifier_path: Literal["regex", "llm", "empty"]


async def classify_answer(answer: str, question: str = "") -> ClassifiedAnswer:
    """Classify a model's free-text answer into YES / NO / ESCAPE.

    Two-tier:
      1. Deterministic head-of-text regex (fast path, ~80% of cases).
      2. Single Haiku structured-output call when regex returns
         ``AMBIGUOUS`` (e.g. the model emitted ``"Copenhagen."`` to a
         "Where?" question).

    Args:
        answer: The model's final visible-text answer (already stripped
            of the ``<agent_metadata>`` envelope).
        question: The user's question (used only by the LLM tier to
            decide whether the question is yes/no-shaped). Optional;
            an empty value still works but slightly degrades classifier
            accuracy on borderline cases.

    Returns:
        ``ClassifiedAnswer`` with the verdict, an optional reason
        (only meaningful for ESCAPE), and the tier that produced it.
    """
    if not answer or not answer.strip():
        return ClassifiedAnswer(
            verdict="ESCAPE",
            reason="the model returned an empty answer",
            classifier_path="empty",
        )

    regex_result = _classify_regex(answer)
    if regex_result.verdict != "AMBIGUOUS":
        return ClassifiedAnswer(
            verdict=regex_result.verdict,
            reason=regex_result.reason,
            classifier_path="regex",
        )

    llm_result = await _classify_llm(answer, question)
    return ClassifiedAnswer(
        verdict=llm_result.verdict,
        reason=llm_result.reason,
        classifier_path="llm",
    )


def render_strict_answer(verdict: StrictVerdict, reason: str = "") -> str:
    """Render the canonical persona-compliant visible text.

    - ``YES`` / ``NO`` render as the bare token (no trailing period —
      the persona's contract is the literal token; FE renders it
      verbatim).
    - ``ESCAPE`` renders the canonical AI-595 escape sentence, with
      the supplied reason interpolated. Falls back to a generic clause
      when ``reason`` is empty.
    """
    if verdict == "YES":
        return "YES"
    if verdict == "NO":
        return "NO"
    cleaned_reason = (reason or "").strip().rstrip(".")
    if not cleaned_reason:
        cleaned_reason = "the question requires more than a yes-or-no answer"
    return f"I cannot answer with only yes or no because {cleaned_reason}."


# ---------------------------------------------------------------------------
# Single-call entry point used by API surfaces and finalize_node
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ClampResult:
    """Rich result of ``clamp_final_answer`` for callers that want to
    record observability attributes on the trace span."""

    text: str
    applied: bool
    verdict: StrictVerdict | None = None
    classifier_path: Literal["regex", "llm", "empty"] | None = None
    original_length: int = 0


async def clamp_final_answer(
    answer: str,
    template_prompt: str,
    question: str = "",
) -> ClampResult:
    """Combined detection + classification + rendering entry point.

    No-op pass-through when:
      - persona is not in strict mode (most turns), or
      - ``answer`` is empty (nothing to clamp).

    For strict-mode turns, classifies and renders the canonical
    output. The full original answer is never modified by this
    function — callers receive the clamped text but can still log
    the original length / contents on the trace span via the
    returned ``ClampResult``.

    Args:
        answer: The model's final answer text, already stripped of
            ``<agent_metadata>`` envelope. (Callers are expected to
            pass through ``strip_agent_metadata_text`` first.)
        template_prompt: User-authored persona text from
            ``user_context.template_prompt``.
        question: The user's question (improves Tier-2 accuracy).

    Returns:
        ``ClampResult``. ``applied=False`` means the answer is
        returned unchanged (not strict mode, feature flag off, or
        empty input).
    """
    # Lazy import to avoid pulling settings during module import.
    from ..core.config import get_persona_config

    if not get_persona_config().strict_enforcement.enabled:
        return ClampResult(text=answer, applied=False, original_length=len(answer or ""))
    if not is_strict_persona(template_prompt):
        return ClampResult(text=answer, applied=False, original_length=len(answer or ""))
    if not answer or not answer.strip():
        return ClampResult(text=answer, applied=False, original_length=0)

    classified = await classify_answer(answer, question)
    rendered = render_strict_answer(classified.verdict, classified.reason)

    logger.info(
        "strict_enforcement_clamp_applied",
        original_length=len(answer),
        clamped_length=len(rendered),
        verdict=classified.verdict,
        classifier_path=classified.classifier_path,
    )

    return ClampResult(
        text=rendered,
        applied=True,
        verdict=classified.verdict,
        classifier_path=classified.classifier_path,
        original_length=len(answer),
    )
