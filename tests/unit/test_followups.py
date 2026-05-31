"""Unit tests for the parallel follow-ups generator.

Mirrors :mod:`test_judge` — pure helpers without LLM, then the public
``generate_followups`` end-to-end with a mocked
``LLMGenerator.generate_structured``. The generator MUST never raise;
every failure returns ``None`` so ``finalize_node`` falls back to an
empty suggestion list.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from pydantic import ValidationError

from retrieval_agent.core.config import FollowupsConfig
from retrieval_agent.graph.nodes.followups import (
    FollowupSuggestions,
    _build_followups_prompt,
    _build_trimmed_prompt,
    generate_followups,
)

# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------


class TestFollowupSuggestionsSchema:
    """Contract enforcement on the structured-output schema.

    2-3 items, plain strings, each <= 200 chars. This is what the FE will
    render as chips; any regression here ships bad UI.
    """

    def test_accepts_two_suggestions(self):
        FollowupSuggestions(suggestions=["What is X?", "How does Y work?"])

    def test_accepts_three_suggestions(self):
        FollowupSuggestions(suggestions=["Q1?", "Q2?", "Q3?"])

    def test_rejects_single_suggestion(self):
        with pytest.raises(ValidationError):
            FollowupSuggestions(suggestions=["only one?"])

    def test_rejects_four_suggestions(self):
        with pytest.raises(ValidationError):
            FollowupSuggestions(suggestions=["a?", "b?", "c?", "d?"])

    def test_rejects_empty_list(self):
        with pytest.raises(ValidationError):
            FollowupSuggestions(suggestions=[])

    def test_rejects_suggestion_over_200_chars(self):
        with pytest.raises(ValidationError):
            FollowupSuggestions(suggestions=["ok?", "x" * 201])

    def test_accepts_suggestion_at_200_chars(self):
        FollowupSuggestions(suggestions=["ok?", "x" * 200])


# ---------------------------------------------------------------------------
# Prompt rendering + shrink-to-fit
# ---------------------------------------------------------------------------


class TestBuildFollowupsPrompt:
    def test_includes_query_answer_and_trace(self):
        prompt = _build_followups_prompt(
            query="What is the java rate in NL?",
            answer="€750/day per [1].",
            tool_trace=[{"name": "perplexity_search", "status": "ok", "result_chars": 42}],
        )
        assert "java rate in NL" in prompt
        assert "€750/day per [1]." in prompt
        assert "perplexity_search" in prompt

    def test_handles_empty_trace(self):
        prompt = _build_followups_prompt(query="q?", answer="a.", tool_trace=[])
        assert "[]" in prompt
        assert "no tool calls were made" in prompt

    def test_handles_blank_query_and_answer(self):
        prompt = _build_followups_prompt(query="", answer="", tool_trace=[])
        assert "(empty)" in prompt


class TestBuildTrimmedPrompt:
    def test_returns_at_start_chars_when_within_budget(self):
        msgs = [ToolMessage(content="x" * 100, name="t1", tool_call_id="1")]
        _, chars_used, _ = _build_trimmed_prompt(
            messages=msgs,
            query="q",
            answer="a",
            max_prompt_chars=10_000,
            max_tool_results=4,
            start_chars_per_result=1000,
            min_chars_per_result=400,
        )
        assert chars_used == 1000

    def test_halves_until_budget_is_met(self):
        # 5 big tool messages — forces the halving path.
        msgs = [
            ToolMessage(content="x" * 3000, name=f"t{i}", tool_call_id=f"id{i}") for i in range(5)
        ]
        _, chars_used, prompt_chars = _build_trimmed_prompt(
            messages=msgs,
            query="q",
            answer="a",
            max_prompt_chars=4_000,
            max_tool_results=5,
            start_chars_per_result=2000,
            min_chars_per_result=200,
        )
        # Either we fit under the budget or we bottomed out at min.
        assert prompt_chars <= 4_000 or chars_used <= 200


# ---------------------------------------------------------------------------
# Public API: generate_followups
# ---------------------------------------------------------------------------


@pytest.fixture
def enabled_followups(monkeypatch):
    """Force the generator ON with tight, predictable limits."""
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.followups.get_followups_config",
        lambda: FollowupsConfig(
            enabled=True,
            model="vertex_ai/gemini-2.5-flash",
            temperature=0.4,
            timeout_ms=2500,
            max_chars_per_tool_result=500,
            max_tool_results=4,
            max_prompt_chars=10_000,
            overflow_min_chars_per_tool_result=200,
            fallback_model="",
        ),
    )


class TestGenerateFollowups:
    @pytest.mark.asyncio
    async def test_returns_none_when_disabled(self, monkeypatch):
        monkeypatch.setattr(
            "retrieval_agent.graph.nodes.followups.get_followups_config",
            lambda: FollowupsConfig(enabled=False),
        )
        assert await generate_followups(messages=[], final_answer="x") is None

    @pytest.mark.asyncio
    async def test_returns_none_on_empty_answer(self, enabled_followups):
        assert await generate_followups(messages=[], final_answer="   ") is None

    @pytest.mark.asyncio
    async def test_returns_list_on_success(self, enabled_followups):
        result = FollowupSuggestions(
            suggestions=["What else about X?", "How does Y compare?"],
        )
        mock_llm = AsyncMock()
        mock_llm.generate_structured = AsyncMock(return_value=result)

        with patch(
            "retrieval_agent.api.dependencies.get_llm_generator",
            return_value=mock_llm,
        ):
            out = await generate_followups(
                messages=[HumanMessage(content="q?")],
                final_answer="answer.",
            )

        assert out == ["What else about X?", "How does Y compare?"]

    @pytest.mark.asyncio
    async def test_returns_none_on_llm_failure(self, enabled_followups):
        mock_llm = AsyncMock()
        mock_llm.generate_structured = AsyncMock(side_effect=RuntimeError("down"))

        with patch(
            "retrieval_agent.api.dependencies.get_llm_generator",
            return_value=mock_llm,
        ):
            out = await generate_followups(
                messages=[HumanMessage(content="q?")],
                final_answer="answer.",
            )

        # Must NOT raise — finalize relies on this.
        assert out is None

    @pytest.mark.asyncio
    async def test_writes_diagnostic_fields_into_usage_out(self, enabled_followups):
        """``model_used`` + ``trimmed`` land regardless of which generator variant
        the LLM class exposes — they come from the follow-ups node itself, not
        the provider. Token-count propagation is covered by the ``with_usage``
        path's integration test in :mod:`test_finalize_parallel_followups`.
        """
        result = FollowupSuggestions(suggestions=["a?", "b?"])

        async def fake_structured(**_kwargs):
            return result

        mock_llm = AsyncMock()
        mock_llm.generate_structured = fake_structured

        usage: dict = {}
        with patch(
            "retrieval_agent.api.dependencies.get_llm_generator",
            return_value=mock_llm,
        ):
            await generate_followups(
                messages=[HumanMessage(content="q?")],
                final_answer="a.",
                usage_out=usage,
            )

        assert usage.get("model_used") == "vertex_ai/gemini-2.5-flash"
        assert usage.get("trimmed") in ("true", "false")

    @pytest.mark.asyncio
    async def test_suggestion_lengths_capped_defensively(self, enabled_followups):
        # Schema already rejects >200-char strings, but the generator
        # also strips + truncates defensively before writing to state.
        # We simulate the schema letting through borderline strings to
        # assert the cleanup path.
        class _LooseResult:
            suggestions = ["  padded question?  ", "normal?"]

        async def fake_structured(**_kwargs):
            return _LooseResult()

        mock_llm = AsyncMock()
        mock_llm.generate_structured = fake_structured

        with patch(
            "retrieval_agent.api.dependencies.get_llm_generator",
            return_value=mock_llm,
        ):
            out = await generate_followups(
                messages=[HumanMessage(content="q?")],
                final_answer="a.",
            )

        assert out is not None
        assert out[0] == "padded question?"  # whitespace stripped
        assert all(len(s) <= 200 for s in out)

    @pytest.mark.asyncio
    async def test_slices_to_current_turn_before_building_trace(self, enabled_followups):
        """Stale tool output from prior turns must NOT leak into the trace.

        We seed a prior turn (HumanMessage → ToolMessage) and a current
        turn (HumanMessage → ToolMessage) and assert only the current
        turn's tool_call lands in the prompt.
        """
        captured: dict = {}

        async def fake_structured(**kwargs):
            captured["prompt"] = kwargs["prompt"]
            return FollowupSuggestions(suggestions=["a?", "b?"])

        mock_llm = AsyncMock()
        mock_llm.generate_structured = fake_structured

        messages = [
            HumanMessage(content="old question?"),
            AIMessage(content="", tool_calls=[{"id": "1", "name": "old_tool", "args": {}}]),
            ToolMessage(content="OLD_RESULT", name="old_tool", tool_call_id="1"),
            AIMessage(content="old answer."),
            HumanMessage(content="new question?"),
            AIMessage(content="", tool_calls=[{"id": "2", "name": "new_tool", "args": {}}]),
            ToolMessage(content="NEW_RESULT", name="new_tool", tool_call_id="2"),
        ]

        with patch(
            "retrieval_agent.api.dependencies.get_llm_generator",
            return_value=mock_llm,
        ):
            await generate_followups(messages=messages, final_answer="new answer.")

        prompt = captured["prompt"]
        assert "NEW_RESULT" in prompt
        assert "OLD_RESULT" not in prompt
