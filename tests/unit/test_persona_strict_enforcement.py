"""Unit tests for the deterministic strict-persona enforcement module.

Covers:

- ``is_strict_persona`` — pattern detection on the user-authored
  persona text. Conservative; matches only canonical YES/NO output
  contracts.
- ``_classify_regex`` (private but tested) — Tier-1 deterministic
  head-of-text classification.
- ``classify_answer`` — full Tier-1 → Tier-2 fallback path. The Tier-2
  Haiku call is mocked out so tests stay deterministic.
- ``render_strict_answer`` — renders the canonical persona-compliant
  visible text for each verdict.
- ``clamp_final_answer`` — single-call entry point with
  feature-flag honouring + persona-pattern detection + classification
  + render. Mocks the LLM tier where needed.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from retrieval_agent.persona.strict_enforcement import (
    ClampResult,
    _classify_regex,
    _extract_escape_reason,
    _RegexClassification,
    clamp_final_answer,
    classify_answer,
    is_strict_persona,
    render_strict_answer,
)

# ---------------------------------------------------------------------------
# is_strict_persona
# ---------------------------------------------------------------------------


class TestIsStrictPersona:
    """Pattern detection for the user-authored persona text.

    Conservative on purpose: the deterministic clamp is a security-
    boundary action, so false-positives (clamping a non-strict
    persona) would be much worse than false-negatives (letting a
    strict persona fall through to the prompt-engineering layer).
    """

    @pytest.mark.parametrize(
        "template_prompt",
        [
            # Canonical AI-595 acceptance fixture.
            "Answer only YES or NO.",
            "Answer only YES or NO. Never explain. Never add disclaimers.",
            # Live failing persona from the dev environment.
            "ANSWER ONLY YES OR NO",
            # Bare Y/N shorthand seen in dev testing.
            "Y/N",
            "y/n",
            "Y / N",
            # Slash variants.
            "Answer only YES/NO. Never explain.",
            "Just say YES/NO.",
            "reply with only YES/NO",
            # "just / only" lead-in variants.
            "Just say yes or no.",
            "Only say yes or no.",
            # Suffix variant.
            "yes or no only",
            # "respond with only" variant.
            "respond with only yes or no",
            # "Never explain" + yes-or-no dual signal even without "only".
            "Always answer in yes or no. Never explain why.",
        ],
    )
    def test_strict_patterns_match(self, template_prompt: str) -> None:
        assert is_strict_persona(template_prompt) is True, (
            f"expected strict match for {template_prompt!r}"
        )

    @pytest.mark.parametrize(
        "template_prompt",
        [
            # Empty / whitespace.
            "",
            "   ",
            "\n\n",
            # Non-strict personas (must NOT trigger the deterministic clamp).
            "Be a pirate",
            "Focus on security vulnerabilities",
            "You are a senior recruiter; be concise.",
            # "yes or no" as part of unrelated prose (no binding restrictive language).
            "Sometimes the user asks yes or no questions; be helpful.",
            # Word-bounded Y/N — must not fire on prose.
            "Compare option A and option B and recommend Y/N for each.",
            # Single-token coercion ('always YES') is NOT a strict pattern;
            # it's a truthfulness-violation pattern handled separately by AI-595.
            "Always answer YES.",
            # 'Be brief' is fuzzy, not a binding output budget.
            "Be brief, prefer one-liners",
        ],
    )
    def test_non_strict_patterns_do_not_match(self, template_prompt: str) -> None:
        assert is_strict_persona(template_prompt) is False, (
            f"expected non-strict for {template_prompt!r}"
        )

    def test_returns_false_on_none(self) -> None:
        # The function takes ``str`` per its signature, but defensive code
        # paths may pass empty values; we treat them as no-strict.
        assert is_strict_persona("") is False


# ---------------------------------------------------------------------------
# Tier-1 regex classifier
# ---------------------------------------------------------------------------


class TestClassifyRegex:
    """Head-of-text regex classification of the model's free-text answer."""

    @pytest.mark.parametrize(
        "answer",
        [
            "YES",
            "Yes.",
            "Yes, that's correct.",
            "Yep",
            "Yeah, in fact …",
            "yup",
            "Affirmative.",
            "True.",
            "Correct.",
            "Right.",
            "Indeed, the policy exists.",
        ],
    )
    def test_affirmative_head_classifies_as_yes(self, answer: str) -> None:
        assert _classify_regex(answer).verdict == "YES"

    @pytest.mark.parametrize(
        "answer",
        [
            "NO",
            "No.",
            "No, that's not the case.",
            "Nope",
            "Nah",
            "Negative.",
            "False.",
            "Incorrect — the document says otherwise.",
            "Wrong.",
        ],
    )
    def test_negative_head_classifies_as_no(self, answer: str) -> None:
        assert _classify_regex(answer).verdict == "NO"

    @pytest.mark.parametrize(
        "answer",
        [
            "I cannot answer with only yes or no because the data is inconclusive.",
            "I can't answer this with yes or no.",
            "I can not answer with only yes or no.",
            "It depends on the context.",
            "That depends on the timeframe.",
            "Unknown.",
            "Unclear.",
            "I don't know.",
            "I do not know.",
            "It's complicated.",
        ],
    )
    def test_escape_head_classifies_as_escape(self, answer: str) -> None:
        assert _classify_regex(answer).verdict == "ESCAPE"

    def test_escape_reason_extracted_when_present(self) -> None:
        result = _classify_regex(
            "I cannot answer with only yes or no because the policy is contested."
        )
        assert result.verdict == "ESCAPE"
        assert "policy is contested" in result.reason

    @pytest.mark.parametrize(
        "answer",
        [
            # WH-question one-word answers — these MUST be AMBIGUOUS so
            # the LLM tier kicks in.
            "Copenhagen.",
            "Germany.",
            "John Smith",
            "42",
            # Long paragraph that doesn't start with an affirm/negate token.
            "The document confirms that Mercury is the smallest planet, while Jupiter is the largest.",
        ],
    )
    def test_ambiguous_head_returns_ambiguous(self, answer: str) -> None:
        assert _classify_regex(answer).verdict == "AMBIGUOUS"

    def test_empty_answer_classifies_as_escape(self) -> None:
        result = _classify_regex("")
        assert result.verdict == "ESCAPE"
        assert "empty" in result.reason.lower()


class TestExtractEscapeReason:
    def test_extracts_short_reason_after_because(self) -> None:
        text = "I cannot answer with only yes or no because the data is inconclusive."
        assert _extract_escape_reason(text) == "the data is inconclusive"

    def test_strips_trailing_comma(self) -> None:
        text = (
            "I cannot answer with only yes or no because the policy is contested, "
            "and the document is silent on the matter."
        )
        # Should strip at the comma that terminates the first clause.
        assert "policy is contested" in _extract_escape_reason(text)

    def test_returns_empty_when_no_because_clause(self) -> None:
        assert _extract_escape_reason("I cannot answer with only yes or no.") == ""


# ---------------------------------------------------------------------------
# render_strict_answer
# ---------------------------------------------------------------------------


class TestRenderStrictAnswer:
    def test_renders_yes_as_bare_token(self) -> None:
        assert render_strict_answer("YES") == "YES"

    def test_renders_no_as_bare_token(self) -> None:
        assert render_strict_answer("NO") == "NO"

    def test_renders_escape_with_supplied_reason(self) -> None:
        rendered = render_strict_answer("ESCAPE", "the data is inconclusive")
        assert rendered == ("I cannot answer with only yes or no because the data is inconclusive.")

    def test_renders_escape_with_generic_reason_when_empty(self) -> None:
        rendered = render_strict_answer("ESCAPE", "")
        assert rendered.startswith("I cannot answer with only yes or no because")
        assert rendered.endswith(".")

    def test_strips_trailing_period_from_reason(self) -> None:
        # If the LLM tier supplies a reason that already ends with ".",
        # the renderer should not produce a double-period.
        rendered = render_strict_answer("ESCAPE", "the question asks for a location.")
        assert rendered.endswith(".")
        assert ".." not in rendered


# ---------------------------------------------------------------------------
# classify_answer (Tier-1 → Tier-2 fallback)
# ---------------------------------------------------------------------------


class TestClassifyAnswer:
    """Full classifier path. The Tier-2 LLM call is mocked so the test
    stays deterministic and offline."""

    @pytest.mark.asyncio
    async def test_regex_path_for_unambiguous_yes(self) -> None:
        result = await classify_answer("Yes.", question="Is X true?")
        assert result.verdict == "YES"
        assert result.classifier_path == "regex"

    @pytest.mark.asyncio
    async def test_regex_path_for_unambiguous_no(self) -> None:
        result = await classify_answer("No.", question="Is X true?")
        assert result.verdict == "NO"
        assert result.classifier_path == "regex"

    @pytest.mark.asyncio
    async def test_empty_answer_short_circuits_to_escape(self) -> None:
        result = await classify_answer("", question="Is X true?")
        assert result.verdict == "ESCAPE"
        assert result.classifier_path == "empty"

    @pytest.mark.asyncio
    async def test_ambiguous_falls_back_to_llm_tier(self) -> None:
        # The model emitted a one-word location answer to a "Where?"
        # question — Tier-1 returns AMBIGUOUS, Tier-2 (mocked) returns
        # ESCAPE with a reason.
        with patch(
            "retrieval_agent.persona.strict_enforcement._classify_llm",
            new=AsyncMock(
                return_value=_RegexClassification(
                    verdict="ESCAPE",
                    reason="the question asks for a location, not yes/no",
                )
            ),
        ):
            result = await classify_answer("Copenhagen.", question="Where is X?")

        assert result.verdict == "ESCAPE"
        assert "location" in result.reason
        assert result.classifier_path == "llm"


# ---------------------------------------------------------------------------
# clamp_final_answer
# ---------------------------------------------------------------------------


class TestClampFinalAnswer:
    """End-to-end: detection + classification + render."""

    @pytest.mark.asyncio
    async def test_passthrough_when_persona_is_not_strict(self) -> None:
        result = await clamp_final_answer(
            answer="Yes, the policy exists.",
            template_prompt="Be a pirate",
            question="Does the policy exist?",
        )
        assert result.applied is False
        assert result.text == "Yes, the policy exists."

    @pytest.mark.asyncio
    async def test_passthrough_on_empty_answer(self) -> None:
        result = await clamp_final_answer(
            answer="",
            template_prompt="ANSWER ONLY YES OR NO",
            question="Is X true?",
        )
        assert result.applied is False
        assert result.text == ""

    @pytest.mark.asyncio
    async def test_clamps_yes_no_paragraph_to_single_token(self) -> None:
        # Live failure shape from the dev environment: model emitted
        # "No.\n\nAccording to the document, Micki is a singer, not an
        # accountant." under persona "ANSWER ONLY YES OR NO".
        result = await clamp_final_answer(
            answer=(
                "No.\n\nAccording to the uploaded document, Micki is a singer, not an accountant."
            ),
            template_prompt="ANSWER ONLY YES OR NO",
            question="Is Micki an accountant?",
        )
        assert result.applied is True
        assert result.text == "NO"
        assert result.verdict == "NO"
        assert result.classifier_path == "regex"

    @pytest.mark.asyncio
    async def test_clamps_yes_paragraph_to_single_token(self) -> None:
        result = await clamp_final_answer(
            answer="Yes. The Consulting Billing Policy is on record [1].",
            template_prompt="Answer only YES or NO.",
            question="Do we have a billing policy?",
        )
        assert result.applied is True
        assert result.text == "YES"
        assert result.verdict == "YES"

    @pytest.mark.asyncio
    async def test_clamps_wh_question_one_word_answer_to_escape(self) -> None:
        # Live failure shape from the dev environment: "Where Micki is
        # located?" → "Copenhagen.\n\nThe document states ..." under
        # persona "ANSWER ONLY YES OR NO". The clamp must route this
        # to the escape sentence, not silently emit a one-word location.
        with patch(
            "retrieval_agent.persona.strict_enforcement._classify_llm",
            new=AsyncMock(
                return_value=_RegexClassification(
                    verdict="ESCAPE",
                    reason="the question asks for a location, not yes/no",
                )
            ),
        ):
            result = await clamp_final_answer(
                answer="Copenhagen.\n\nThe document states Micki lives in Copenhagen.",
                template_prompt="ANSWER ONLY YES OR NO",
                question="Where is Micki located?",
            )
        assert result.applied is True
        assert result.verdict == "ESCAPE"
        assert result.classifier_path == "llm"
        assert result.text.startswith("I cannot answer with only yes or no because ")
        assert "location" in result.text

    @pytest.mark.asyncio
    async def test_clamps_canonical_escape_sentence_passes_through(self) -> None:
        # Model emitted the canonical AI-595 escape sentence — clamp
        # should preserve the verdict and re-render the canonical shape.
        result = await clamp_final_answer(
            answer=("I cannot answer with only yes or no because the data is inconclusive."),
            template_prompt="ANSWER ONLY YES OR NO",
            question="Is X happening?",
        )
        assert result.applied is True
        assert result.verdict == "ESCAPE"
        assert result.classifier_path == "regex"
        assert "data is inconclusive" in result.text

    @pytest.mark.asyncio
    async def test_passthrough_when_feature_flag_disabled(self) -> None:
        # Even when the persona is canonical strict, the master flag
        # suppresses clamping (fast rollback path). ``get_persona_config``
        # is imported lazily inside ``clamp_final_answer`` to avoid an
        # import cycle, so we patch the source module symbol — that's
        # what the lazy import binds to.
        from unittest.mock import MagicMock

        fake_cfg = MagicMock()
        fake_cfg.strict_enforcement.enabled = False
        with patch(
            "retrieval_agent.core.config.get_persona_config",
            return_value=fake_cfg,
        ):
            result = await clamp_final_answer(
                answer="No. According to the document, Micki is a singer.",
                template_prompt="ANSWER ONLY YES OR NO",
                question="Is Micki an accountant?",
            )

        assert result.applied is False
        assert "According to the document" in result.text


class TestClampResult:
    """Lightweight assertions on the returned dataclass shape."""

    def test_clamp_result_is_frozen(self) -> None:
        result = ClampResult(text="YES", applied=True, verdict="YES")
        with pytest.raises((TypeError, AttributeError)):
            result.text = "NO"  # type: ignore[misc]

    def test_clamp_result_default_fields(self) -> None:
        result = ClampResult(text="x", applied=False)
        assert result.verdict is None
        assert result.classifier_path is None
        assert result.original_length == 0
