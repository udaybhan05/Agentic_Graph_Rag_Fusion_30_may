"""Unit tests for the parallel adaptive judge (Spec 017 follow-up).

These tests cover the pure helpers (``_summarise_tool_trace``,
``_last_human_query``, ``_build_judge_prompt``) without an LLM, plus the
public ``judge_response`` end-to-end with a mocked
``LLMGenerator.generate_structured``.

The judge MUST never raise — every failure path returns ``None`` so
``finalize_node`` can fall back to its deterministic computation.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from retrieval_agent.core.config import JudgeConfig
from retrieval_agent.graph.nodes.judge import (
    JudgeVerdict,
    _build_judge_prompt,
    _build_trimmed_prompt,
    _last_human_query,
    _should_downgrade_simple_turn,
    _summarise_tool_trace,
    judge_response,
)

# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


class TestLastHumanQuery:
    def test_returns_last_human_text(self) -> None:
        msgs = [
            HumanMessage(content="first"),
            AIMessage(content="reply"),
            HumanMessage(content="second"),
        ]
        assert _last_human_query(msgs) == "second"

    def test_returns_empty_when_no_human(self) -> None:
        assert _last_human_query([AIMessage(content="x")]) == ""

    def test_flattens_list_content(self) -> None:
        """Anthropic returns content as a list — must be flattened."""
        msg = HumanMessage(content=[{"type": "text", "text": "hello"}])
        assert _last_human_query([msg]) == "hello"


class TestSummariseToolTrace:
    def test_empty_when_no_tools(self) -> None:
        assert (
            _summarise_tool_trace(
                [HumanMessage(content="x"), AIMessage(content="y")],
                max_results=5,
                max_chars_per_result=100,
            )
            == []
        )

    def test_collects_each_tool_message(self) -> None:
        msgs = [
            ToolMessage(content="result1", name="weaviate_search", tool_call_id="t1"),
            ToolMessage(content="result2", name="neo4j_search", tool_call_id="t2"),
        ]
        trace = _summarise_tool_trace(msgs, max_results=10, max_chars_per_result=100)
        assert len(trace) == 2
        assert trace[0]["name"] == "weaviate_search"
        assert trace[0]["status"] == "ok"
        assert trace[0]["result_chars"] == len("result1")
        assert trace[1]["name"] == "neo4j_search"

    def test_truncates_content_preview(self) -> None:
        msg = ToolMessage(content="x" * 5000, name="big", tool_call_id="t1")
        trace = _summarise_tool_trace([msg], max_results=5, max_chars_per_result=200)
        assert len(trace[0]["content_preview"]) == 200
        assert trace[0]["result_chars"] == 5000  # un-truncated length preserved

    def test_caps_number_of_results_keeps_most_recent(self) -> None:
        # The judge cares about the tool calls the agent actually used
        # right before writing the final answer. When the current turn
        # has more ToolMessages than ``max_results``, we keep the LAST N
        # so superseded early scouting calls don't crowd out the final
        # batch still visible in the agent's prompt window.
        msgs = [
            ToolMessage(content=f"r{i}", name=f"t{i}", tool_call_id=f"id{i}") for i in range(20)
        ]
        trace = _summarise_tool_trace(msgs, max_results=3, max_chars_per_result=50)
        assert len(trace) == 3
        assert [t["name"] for t in trace] == ["t17", "t18", "t19"]

    def test_marks_error_status(self) -> None:
        msg = ToolMessage(content="boom", name="t", tool_call_id="x")
        msg.status = "error"  # type: ignore[attr-defined]
        trace = _summarise_tool_trace([msg], max_results=5, max_chars_per_result=100)
        assert trace[0]["status"] == "error"

    def test_excludes_non_retrieval_tool_messages(self) -> None:
        msgs = [
            ToolMessage(content="real result", name="perplexity_search", tool_call_id="t1"),
            ToolMessage(
                content='{"type":"clarification_request"}',
                name="request_clarification",
                tool_call_id="t2",
            ),
            ToolMessage(content="internal plan", name="analyze_and_plan", tool_call_id="t3"),
        ]
        trace = _summarise_tool_trace(msgs, max_results=10, max_chars_per_result=100)
        assert [t["name"] for t in trace] == ["perplexity_search"]

    def test_non_retrieval_excluded_before_max_results_cap(self) -> None:
        # Filter must run *before* the most-recent-N cap — otherwise a
        # trailing non-retrieval msg would displace an older real retrieval.
        msgs = [
            ToolMessage(content="r1", name="perplexity_search", tool_call_id="t1"),
            ToolMessage(content="r2", name="perplexity_search", tool_call_id="t2"),
            ToolMessage(
                content='{"type":"clarification_request"}',
                name="request_clarification",
                tool_call_id="t3",
            ),
        ]
        trace = _summarise_tool_trace(msgs, max_results=2, max_chars_per_result=50)
        assert [t["name"] for t in trace] == ["perplexity_search", "perplexity_search"]


class TestBuildJudgePrompt:
    def test_includes_query_answer_and_trace(self) -> None:
        prompt = _build_judge_prompt(
            query="what is X?",
            answer="X is Y [1].",
            tool_trace=[{"name": "weaviate", "status": "ok"}],
        )
        assert "<user_question>" in prompt
        assert "what is X?" in prompt
        assert "<assistant_final_answer>" in prompt
        assert "X is Y [1]." in prompt
        assert "<tool_trace>" in prompt
        assert "weaviate" in prompt

    def test_handles_empty_trace(self) -> None:
        prompt = _build_judge_prompt(
            query="hi",
            answer="hello",
            tool_trace=[],
        )
        assert "no tool calls were made" in prompt

    def test_handles_blank_query_and_answer(self) -> None:
        """Blank inputs must render placeholders, not crash."""
        prompt = _build_judge_prompt(query="  ", answer="", tool_trace=[])
        assert "(empty)" in prompt


# ---------------------------------------------------------------------------
# judge_response — end-to-end with mocked LLM
# ---------------------------------------------------------------------------


@pytest.fixture
def enabled_judge(monkeypatch):
    """Force the judge ON with a tight, predictable config."""
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.judge.get_judge_config",
        lambda: JudgeConfig(
            enabled=True,
            model="vertex_ai/gemini-2.5-pro",
            temperature=0.0,
            timeout_ms=2500,
            max_chars_per_tool_result=200,
            max_tool_results=4,
        ),
    )


class TestJudgeResponse:
    @pytest.mark.asyncio
    async def test_returns_none_when_disabled(self, monkeypatch) -> None:
        monkeypatch.setattr(
            "retrieval_agent.graph.nodes.judge.get_judge_config",
            lambda: JudgeConfig(enabled=False),
        )
        result = await judge_response(messages=[], final_answer="anything")
        assert result is None

    @pytest.mark.asyncio
    async def test_returns_none_for_empty_answer(self, enabled_judge) -> None:
        # Empty answer → judge has nothing meaningful to score; finalize
        # falls back to deterministic ``unknown``/``not_applicable``.
        assert await judge_response(messages=[], final_answer="   ") is None

    @pytest.mark.asyncio
    async def test_returns_verdict_on_success(self, enabled_judge) -> None:
        verdict = JudgeVerdict(
            confidence="high",
            grounding="fully_grounded",
            reasoning="Cited [1] and [2] from weaviate_search.",
        )
        mock_llm = AsyncMock()
        mock_llm.generate_structured = AsyncMock(return_value=verdict)

        with patch(
            "retrieval_agent.api.dependencies.get_llm_generator",
            return_value=mock_llm,
        ):
            result = await judge_response(
                messages=[HumanMessage(content="java rate NL?")],
                final_answer="€750/day [1].",
            )

        assert result is not None
        assert result.confidence == "high"
        assert result.grounding == "fully_grounded"

    @pytest.mark.asyncio
    async def test_returns_none_on_llm_failure(self, enabled_judge) -> None:
        mock_llm = AsyncMock()
        mock_llm.generate_structured = AsyncMock(side_effect=RuntimeError("provider down"))

        with patch(
            "retrieval_agent.api.dependencies.get_llm_generator",
            return_value=mock_llm,
        ):
            result = await judge_response(
                messages=[HumanMessage(content="x")],
                final_answer="y",
            )
        # Must NOT raise — finalize relies on this.
        assert result is None

    @pytest.mark.asyncio
    async def test_strips_legacy_metadata_tag_before_scoring(self, enabled_judge) -> None:
        """If a stale ``<agent_metadata>`` tag survives the prompt, scrub it.

        The judge should never see the agent's self-declared metadata —
        otherwise it would just parrot those values back, defeating the
        purpose of independent calibration.
        """
        captured_prompt: dict = {}

        async def fake_structured(**kwargs):
            captured_prompt["prompt"] = kwargs["prompt"]
            return JudgeVerdict(
                confidence="medium",
                grounding="partial",
                reasoning="ok",
            )

        mock_llm = AsyncMock()
        mock_llm.generate_structured = fake_structured

        legacy = (
            "Here is the answer.\n\n"
            "<agent_metadata>"
            "<confidence>high</confidence>"
            "<grounding>fully_grounded</grounding>"
            "<reasoning>x</reasoning>"
            "</agent_metadata>"
        )
        with patch(
            "retrieval_agent.api.dependencies.get_llm_generator",
            return_value=mock_llm,
        ):
            await judge_response(
                messages=[HumanMessage(content="q")],
                final_answer=legacy,
            )

        assert "<agent_metadata>" not in captured_prompt["prompt"]
        assert "Here is the answer." in captured_prompt["prompt"]

    @pytest.mark.asyncio
    async def test_rejects_invalid_confidence_value(self, enabled_judge) -> None:
        """A non-canonical literal slipping through Pydantic must be rejected.

        We simulate this by patching Pydantic out of the path: the mock
        returns a model where ``confidence`` is not in ``CONFIDENCE_LEVELS``.
        Defence-in-depth check inside ``judge_response`` should null it.
        """

        class _Bogus:
            confidence = "very_high"
            grounding = "fully_grounded"
            reasoning = "x"

        mock_llm = AsyncMock()
        mock_llm.generate_structured = AsyncMock(return_value=_Bogus())

        with patch(
            "retrieval_agent.api.dependencies.get_llm_generator",
            return_value=mock_llm,
        ):
            result = await judge_response(
                messages=[HumanMessage(content="q")],
                final_answer="answer",
            )
        assert result is None


# ---------------------------------------------------------------------------
# 018 §5.1 — prompt-budget trimming and fallback-model retry
# ---------------------------------------------------------------------------


class TestBuildTrimmedPrompt:
    """Pure tests for the trim helper — no LLM involved."""

    def _heavy_tool_messages(self, count: int, size: int) -> list[ToolMessage]:
        return [
            ToolMessage(content="x" * size, name=f"tool_{i}", tool_call_id=f"id{i}")
            for i in range(count)
        ]

    def test_returns_prompt_at_start_chars_when_within_budget(self) -> None:
        """No trimming when the un-trimmed prompt already fits."""
        msgs = self._heavy_tool_messages(count=2, size=500)
        prompt, chars_used, length = _build_trimmed_prompt(
            messages=msgs,
            query="q",
            answer="a",
            max_prompt_chars=100_000,
            max_tool_results=8,
            start_chars_per_result=2000,
            min_chars_per_result=500,
        )
        assert chars_used == 2000
        assert length <= 100_000
        assert "tool_0" in prompt

    def test_halves_until_budget_is_met(self) -> None:
        """Overflow → repeatedly halve until the rendered prompt fits."""
        # 10 tools × 3000 chars ≈ 30k+ of preview alone — well above 5k.
        msgs = self._heavy_tool_messages(count=10, size=3000)
        _, chars_used, length = _build_trimmed_prompt(
            messages=msgs,
            query="q",
            answer="a",
            max_prompt_chars=5_000,
            max_tool_results=10,
            start_chars_per_result=3000,
            min_chars_per_result=200,
        )
        # Must have shrunk below the starting cap.
        assert chars_used < 3000
        # And the result must actually fit the budget.
        assert length <= 5_000

    def test_stops_at_min_chars_when_still_too_big(self) -> None:
        """If even the minimum preview overflows, return the smallest we
        built and let the caller swap models."""
        # 50 tools × 1000 chars — even at 200 chars preview × 50 ≈ 10k,
        # which is still over a 3k budget once the scaffolding is added.
        msgs = self._heavy_tool_messages(count=50, size=1000)
        _, chars_used, length = _build_trimmed_prompt(
            messages=msgs,
            query="q",
            answer="a",
            max_prompt_chars=3_000,
            max_tool_results=50,
            start_chars_per_result=1000,
            min_chars_per_result=200,
        )
        # We must not go below the configured floor.
        assert chars_used >= 200
        # And length is expected to exceed budget — that's the signal to
        # the caller that fallback_model must be used.
        assert length > 3_000


#: Smallest values the real ``JudgeConfig`` validator permits (see
#: ``src/retrieval_agent/core/config.py``). Using realistic minimums keeps
#: the overflow tests honest — they still trigger the path by sending
#: heavy tool messages, not by shrinking the budget below production
#: floors.
_MIN_PROMPT_CHARS = 2_000
_MIN_OVERFLOW_FLOOR = 400


@pytest.fixture
def overflow_judge(monkeypatch):
    """Judge config forced to the smallest realistic prompt budget.

    Heavy tool messages (≥ 3 × 5000 chars) guarantee the trimmed prompt
    still blows past :data:`_MIN_PROMPT_CHARS`, exercising the fallback
    path without violating the config validator.
    """
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.judge.get_judge_config",
        lambda: JudgeConfig(
            enabled=True,
            model="vertex_ai/gemini-2.5-pro",
            temperature=0.0,
            timeout_ms=2500,
            max_chars_per_tool_result=500,
            max_tool_results=8,
            max_prompt_chars=_MIN_PROMPT_CHARS,
            overflow_min_chars_per_tool_result=_MIN_OVERFLOW_FLOOR,
            fallback_model="vertex_ai/gemini-2.5-flash",
        ),
    )


@pytest.fixture
def overflow_judge_no_fallback(monkeypatch):
    """Overflow config with ``fallback_model`` disabled (same min budget)."""
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.judge.get_judge_config",
        lambda: JudgeConfig(
            enabled=True,
            model="vertex_ai/gemini-2.5-pro",
            temperature=0.0,
            timeout_ms=2500,
            max_chars_per_tool_result=500,
            max_tool_results=8,
            max_prompt_chars=_MIN_PROMPT_CHARS,
            overflow_min_chars_per_tool_result=_MIN_OVERFLOW_FLOOR,
            fallback_model="",
        ),
    )


class TestJudgeResponseOverflow:
    @pytest.mark.asyncio
    async def test_fallback_model_used_on_overflow(self, overflow_judge) -> None:
        """Overflow + fallback set → judge invokes the fallback model.

        We assert that the ``model`` kwarg passed through to the LLM
        matches ``fallback_model``, not ``model``.
        """
        captured: dict[str, str] = {}

        async def fake_structured(**kwargs):
            captured["model"] = kwargs["model"]
            return JudgeVerdict(confidence="high", grounding="fully_grounded", reasoning="ok")

        mock_llm = AsyncMock()
        mock_llm.generate_structured = fake_structured
        # Force detection off the usage-capturing path so ``kwargs``
        # inspection is straightforward.
        type(mock_llm).generate_structured_with_usage = None  # type: ignore[attr-defined]

        # Long tool content guarantees overflow.
        heavy = [
            ToolMessage(content="x" * 5000, name=f"t{i}", tool_call_id=f"id{i}") for i in range(6)
        ]
        usage: dict = {}
        with patch(
            "retrieval_agent.api.dependencies.get_llm_generator",
            return_value=mock_llm,
        ):
            result = await judge_response(
                messages=[HumanMessage(content="q"), *heavy],
                final_answer="answer",
                usage_out=usage,
            )

        assert result is not None
        assert captured["model"] == "vertex_ai/gemini-2.5-flash"
        assert usage["model_used"] == "vertex_ai/gemini-2.5-flash"
        # The ``trimmed`` flag flips to ``"true"`` only when the shrink
        # loop actually succeeded in dropping below ``start_chars``. With
        # the floor set equal to the halved cap, the loop bails before
        # shrinking and the fallback model is chosen instead — so the
        # value here is expected to stay ``"false"`` while ``model_used``
        # reports the flash-class fallback. This pair tells an operator
        # "prompt was always oversized; we swapped provider to cope".
        assert usage["trimmed"] == "false"
        # 018 §5.5 — prompt literally couldn't fit, so the fallback fired
        # for the overflow reason, not the simple-turn heuristic.
        assert usage["downgrade_reason"] == "overflow"

    @pytest.mark.asyncio
    async def test_trimmed_true_when_shrink_succeeds(self, monkeypatch) -> None:
        """When there's room to halve the per-result cap and land back
        under budget, the judge keeps using the primary model and tags
        ``usage_out["trimmed"] = "true"``.

        Separate config because :func:`overflow_judge` locks the floor
        equal to the halved cap, preventing a successful shrink. Here we
        use a 900-char start cap that can halve to 450 (≥ the 400 floor),
        giving the loop one successful contraction step.
        """
        monkeypatch.setattr(
            "retrieval_agent.graph.nodes.judge.get_judge_config",
            lambda: JudgeConfig(
                enabled=True,
                model="vertex_ai/gemini-2.5-pro",
                temperature=0.0,
                timeout_ms=2500,
                max_chars_per_tool_result=900,
                max_tool_results=4,
                max_prompt_chars=2_500,
                overflow_min_chars_per_tool_result=400,
                fallback_model="vertex_ai/gemini-2.5-flash",
            ),
        )

        captured: dict[str, str] = {}

        async def fake_structured(**kwargs):
            captured["model"] = kwargs["model"]
            return JudgeVerdict(confidence="medium", grounding="partial", reasoning="ok")

        mock_llm = AsyncMock()
        mock_llm.generate_structured = fake_structured
        type(mock_llm).generate_structured_with_usage = None  # type: ignore[attr-defined]

        heavy = [
            ToolMessage(content="y" * 3000, name=f"t{i}", tool_call_id=f"id{i}") for i in range(4)
        ]
        usage: dict = {}
        with patch(
            "retrieval_agent.api.dependencies.get_llm_generator",
            return_value=mock_llm,
        ):
            result = await judge_response(
                messages=[HumanMessage(content="q"), *heavy],
                final_answer="answer",
                usage_out=usage,
            )

        assert result is not None
        # Shrink succeeded → primary model handled it.
        assert captured["model"] == "vertex_ai/gemini-2.5-pro"
        assert usage["model_used"] == "vertex_ai/gemini-2.5-pro"
        assert usage["trimmed"] == "true"

    @pytest.mark.asyncio
    async def test_overflow_without_fallback_still_calls_primary(
        self, overflow_judge_no_fallback
    ) -> None:
        """Overflow + no fallback → judge still tries primary (legacy path)."""
        captured: dict[str, str] = {}

        async def fake_structured(**kwargs):
            captured["model"] = kwargs["model"]
            return JudgeVerdict(confidence="medium", grounding="partial", reasoning="ok")

        mock_llm = AsyncMock()
        mock_llm.generate_structured = fake_structured
        type(mock_llm).generate_structured_with_usage = None  # type: ignore[attr-defined]

        heavy = [
            ToolMessage(content="x" * 5000, name=f"t{i}", tool_call_id=f"id{i}") for i in range(6)
        ]
        with patch(
            "retrieval_agent.api.dependencies.get_llm_generator",
            return_value=mock_llm,
        ):
            result = await judge_response(
                messages=[HumanMessage(content="q"), *heavy],
                final_answer="answer",
            )

        assert result is not None
        assert captured["model"] == "vertex_ai/gemini-2.5-pro"

    @pytest.mark.asyncio
    async def test_primary_failure_retries_on_fallback(self, enabled_judge) -> None:
        """Primary model raises → judge retries against fallback_model."""
        # enabled_judge is tight but has no fallback — patch in a fallback.
        judge_cfg = JudgeConfig(
            enabled=True,
            model="vertex_ai/gemini-2.5-pro",
            temperature=0.0,
            timeout_ms=2500,
            max_chars_per_tool_result=200,
            max_tool_results=4,
            max_prompt_chars=60_000,
            overflow_min_chars_per_tool_result=100,
            fallback_model="vertex_ai/gemini-2.5-flash",
        )
        with patch(
            "retrieval_agent.graph.nodes.judge.get_judge_config",
            return_value=judge_cfg,
        ):
            calls: list[str] = []

            async def fake_structured(**kwargs):
                calls.append(kwargs["model"])
                if kwargs["model"] == "vertex_ai/gemini-2.5-pro":
                    raise RuntimeError("primary down")
                return JudgeVerdict(
                    confidence="high",
                    grounding="fully_grounded",
                    reasoning="recovered via fallback",
                )

            mock_llm = AsyncMock()
            mock_llm.generate_structured = fake_structured
            type(mock_llm).generate_structured_with_usage = None  # type: ignore[attr-defined]

            usage: dict = {}
            with patch(
                "retrieval_agent.api.dependencies.get_llm_generator",
                return_value=mock_llm,
            ):
                result = await judge_response(
                    messages=[HumanMessage(content="q")],
                    final_answer="answer",
                    usage_out=usage,
                )

        assert result is not None
        # Primary first, then fallback.
        assert calls == ["vertex_ai/gemini-2.5-pro", "vertex_ai/gemini-2.5-flash"]
        assert usage["model_used"] == "vertex_ai/gemini-2.5-flash"

    @pytest.mark.asyncio
    async def test_primary_failure_without_fallback_returns_none(self, enabled_judge) -> None:
        """Primary fails, no fallback configured → return None (legacy)."""
        calls: list[str] = []

        async def fake_structured(**kwargs):
            calls.append(kwargs["model"])
            raise RuntimeError("primary down")

        mock_llm = AsyncMock()
        mock_llm.generate_structured = fake_structured
        type(mock_llm).generate_structured_with_usage = None  # type: ignore[attr-defined]

        with patch(
            "retrieval_agent.api.dependencies.get_llm_generator",
            return_value=mock_llm,
        ):
            result = await judge_response(
                messages=[HumanMessage(content="q")],
                final_answer="answer",
            )
        assert result is None
        # Only one attempt — we never invoked a fallback.
        assert calls == ["vertex_ai/gemini-2.5-pro"]


# ---------------------------------------------------------------------------
# 018 §5.5 — simple-turn downgrade
# ---------------------------------------------------------------------------


class TestShouldDowngradeSimpleTurn:
    """Pure-function tests for the downgrade heuristic.

    Kept separate from the end-to-end judge tests so the decision table is
    readable as a spec (one row per "should this turn route to Flash?").
    """

    _META = {
        "tool_id": "weaviate",
        "status": "success",
        "result_count": 5,
        "is_empty": False,
        "has_errors": False,
        "latency_ms": 120,
        "max_relevance_score": 0.85,
    }

    def test_downgrades_on_single_round_high_signal(self) -> None:
        assert _should_downgrade_simple_turn(
            tool_rounds=1,
            tool_output_metas=[self._META],
            downgrade_enabled=True,
            fallback_model="vertex_ai/gemini-2.5-flash",
            relevance_floor=0.6,
        )

    def test_disabled_flag_blocks_downgrade(self) -> None:
        assert not _should_downgrade_simple_turn(
            tool_rounds=1,
            tool_output_metas=[self._META],
            downgrade_enabled=False,
            fallback_model="vertex_ai/gemini-2.5-flash",
            relevance_floor=0.6,
        )

    def test_no_fallback_blocks_downgrade(self) -> None:
        """Flag on but no fallback configured → no-op (can't downgrade to nothing)."""
        assert not _should_downgrade_simple_turn(
            tool_rounds=1,
            tool_output_metas=[self._META],
            downgrade_enabled=True,
            fallback_model="",
            relevance_floor=0.6,
        )

    def test_multi_round_blocks_downgrade(self) -> None:
        """2+ rounds almost always means iterative reasoning → keep Pro."""
        assert not _should_downgrade_simple_turn(
            tool_rounds=2,
            tool_output_metas=[self._META, self._META],
            downgrade_enabled=True,
            fallback_model="vertex_ai/gemini-2.5-flash",
            relevance_floor=0.6,
        )

    def test_multi_tool_blocks_downgrade(self) -> None:
        """Two tools in one round = agent hedged; keep Pro for calibration."""
        other = {**self._META, "tool_id": "neo4j"}
        assert not _should_downgrade_simple_turn(
            tool_rounds=1,
            tool_output_metas=[self._META, other],
            downgrade_enabled=True,
            fallback_model="vertex_ai/gemini-2.5-flash",
            relevance_floor=0.6,
        )

    def test_low_relevance_blocks_downgrade(self) -> None:
        """Weak hit → keep Pro so nuanced reasoning earns its cost."""
        weak = {**self._META, "max_relevance_score": 0.4}
        assert not _should_downgrade_simple_turn(
            tool_rounds=1,
            tool_output_metas=[weak],
            downgrade_enabled=True,
            fallback_model="vertex_ai/gemini-2.5-flash",
            relevance_floor=0.6,
        )

    def test_empty_tool_blocks_downgrade(self) -> None:
        """``status != success`` disqualifies — agent needs to reason about failure."""
        empty = {**self._META, "status": "empty", "result_count": 0, "is_empty": True}
        assert not _should_downgrade_simple_turn(
            tool_rounds=1,
            tool_output_metas=[empty],
            downgrade_enabled=True,
            fallback_model="vertex_ai/gemini-2.5-flash",
            relevance_floor=0.6,
        )

    def test_zero_result_count_blocks_downgrade(self) -> None:
        """Success status but zero results is still disqualifying."""
        zero = {**self._META, "result_count": 0}
        assert not _should_downgrade_simple_turn(
            tool_rounds=1,
            tool_output_metas=[zero],
            downgrade_enabled=True,
            fallback_model="vertex_ai/gemini-2.5-flash",
            relevance_floor=0.6,
        )

    def test_missing_metas_blocks_downgrade(self) -> None:
        """No metas captured (legacy checkpoint) → play it safe."""
        assert not _should_downgrade_simple_turn(
            tool_rounds=1,
            tool_output_metas=None,
            downgrade_enabled=True,
            fallback_model="vertex_ai/gemini-2.5-flash",
            relevance_floor=0.6,
        )
        assert not _should_downgrade_simple_turn(
            tool_rounds=1,
            tool_output_metas=[],
            downgrade_enabled=True,
            fallback_model="vertex_ai/gemini-2.5-flash",
            relevance_floor=0.6,
        )

    def test_relevance_exactly_at_floor_downgrades(self) -> None:
        """Boundary case — floor is inclusive."""
        at_floor = {**self._META, "max_relevance_score": 0.6}
        assert _should_downgrade_simple_turn(
            tool_rounds=1,
            tool_output_metas=[at_floor],
            downgrade_enabled=True,
            fallback_model="vertex_ai/gemini-2.5-flash",
            relevance_floor=0.6,
        )


@pytest.fixture
def simple_turn_judge(monkeypatch):
    """Judge config with simple-turn downgrade enabled and a non-overflow budget.

    Enables :attr:`JudgeConfig.downgrade_on_simple_turns` and supplies a
    ``fallback_model`` so the end-to-end tests below can assert on actual
    model routing.
    """
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.judge.get_judge_config",
        lambda: JudgeConfig(
            enabled=True,
            model="vertex_ai/gemini-2.5-pro",
            temperature=0.0,
            timeout_ms=2500,
            max_chars_per_tool_result=200,
            max_tool_results=4,
            max_prompt_chars=60_000,
            overflow_min_chars_per_tool_result=100,
            fallback_model="vertex_ai/gemini-2.5-flash",
            downgrade_on_simple_turns=True,
            simple_turn_relevance_floor=0.6,
        ),
    )


class TestJudgeResponseSimpleTurnDowngrade:
    """End-to-end tests proving ``judge_response`` honours the §5.5 flag."""

    _STRONG_META = {
        "tool_id": "weaviate",
        "status": "success",
        "result_count": 5,
        "is_empty": False,
        "has_errors": False,
        "latency_ms": 120,
        "max_relevance_score": 0.85,
    }

    @pytest.mark.asyncio
    async def test_simple_turn_routes_to_fallback(self, simple_turn_judge) -> None:
        """Single productive round + strong hit → judge calls Flash, not Pro."""
        captured: dict[str, str] = {}

        async def fake_structured(**kwargs):
            captured["model"] = kwargs["model"]
            return JudgeVerdict(confidence="high", grounding="fully_grounded", reasoning="ok")

        mock_llm = AsyncMock()
        mock_llm.generate_structured = fake_structured
        type(mock_llm).generate_structured_with_usage = None  # type: ignore[attr-defined]

        msgs = [
            HumanMessage(content="how many employees?"),
            ToolMessage(content="Found 5 rows", name="weaviate", tool_call_id="t0"),
        ]
        usage: dict = {}
        with patch(
            "retrieval_agent.api.dependencies.get_llm_generator",
            return_value=mock_llm,
        ):
            result = await judge_response(
                messages=msgs,
                final_answer="5 employees",
                usage_out=usage,
                tool_rounds=1,
                tool_output_metas=[self._STRONG_META],
            )

        assert result is not None
        assert captured["model"] == "vertex_ai/gemini-2.5-flash"
        assert usage["model_used"] == "vertex_ai/gemini-2.5-flash"
        assert usage["downgrade_reason"] == "simple_turn"

    @pytest.mark.asyncio
    async def test_weak_hit_keeps_primary_model(self, simple_turn_judge) -> None:
        """Relevance below floor → stay on Pro even for single-round turns."""
        captured: dict[str, str] = {}

        async def fake_structured(**kwargs):
            captured["model"] = kwargs["model"]
            return JudgeVerdict(confidence="low", grounding="partial", reasoning="weak evidence")

        mock_llm = AsyncMock()
        mock_llm.generate_structured = fake_structured
        type(mock_llm).generate_structured_with_usage = None  # type: ignore[attr-defined]

        weak_meta = {**self._STRONG_META, "max_relevance_score": 0.3}
        msgs = [
            HumanMessage(content="any mention?"),
            ToolMessage(content="weak hit", name="weaviate", tool_call_id="t0"),
        ]
        usage: dict = {}
        with patch(
            "retrieval_agent.api.dependencies.get_llm_generator",
            return_value=mock_llm,
        ):
            result = await judge_response(
                messages=msgs,
                final_answer="some info",
                usage_out=usage,
                tool_rounds=1,
                tool_output_metas=[weak_meta],
            )

        assert result is not None
        assert captured["model"] == "vertex_ai/gemini-2.5-pro"
        assert usage["model_used"] == "vertex_ai/gemini-2.5-pro"
        assert usage["downgrade_reason"] == ""

    @pytest.mark.asyncio
    async def test_multi_round_keeps_primary_model(self, simple_turn_judge) -> None:
        """tool_rounds=2 means iterative work — Pro stays on the job."""
        captured: dict[str, str] = {}

        async def fake_structured(**kwargs):
            captured["model"] = kwargs["model"]
            return JudgeVerdict(confidence="high", grounding="fully_grounded", reasoning="ok")

        mock_llm = AsyncMock()
        mock_llm.generate_structured = fake_structured
        type(mock_llm).generate_structured_with_usage = None  # type: ignore[attr-defined]

        msgs = [
            HumanMessage(content="tell me everything"),
            ToolMessage(content="r1", name="weaviate", tool_call_id="t0"),
            ToolMessage(content="r2", name="weaviate", tool_call_id="t1"),
        ]
        usage: dict = {}
        with patch(
            "retrieval_agent.api.dependencies.get_llm_generator",
            return_value=mock_llm,
        ):
            result = await judge_response(
                messages=msgs,
                final_answer="summary",
                usage_out=usage,
                tool_rounds=2,
                tool_output_metas=[self._STRONG_META, self._STRONG_META],
            )

        assert result is not None
        assert captured["model"] == "vertex_ai/gemini-2.5-pro"
        assert usage["downgrade_reason"] == ""

    @pytest.mark.asyncio
    async def test_overflow_beats_simple_turn_when_both_apply(self, monkeypatch) -> None:
        """Both heuristics fire → overflow wins because the prompt literally
        won't fit the primary model. ``downgrade_reason`` reports ``overflow``.
        """
        monkeypatch.setattr(
            "retrieval_agent.graph.nodes.judge.get_judge_config",
            lambda: JudgeConfig(
                enabled=True,
                model="vertex_ai/gemini-2.5-pro",
                temperature=0.0,
                timeout_ms=2500,
                max_chars_per_tool_result=500,
                max_tool_results=8,
                max_prompt_chars=2_000,
                overflow_min_chars_per_tool_result=400,
                fallback_model="vertex_ai/gemini-2.5-flash",
                downgrade_on_simple_turns=True,
                simple_turn_relevance_floor=0.6,
            ),
        )

        captured: dict[str, str] = {}

        async def fake_structured(**kwargs):
            captured["model"] = kwargs["model"]
            return JudgeVerdict(confidence="high", grounding="fully_grounded", reasoning="ok")

        mock_llm = AsyncMock()
        mock_llm.generate_structured = fake_structured
        type(mock_llm).generate_structured_with_usage = None  # type: ignore[attr-defined]

        # Single-round "simple turn" but heavy enough to overflow.
        heavy = [
            ToolMessage(content="x" * 5000, name=f"t{i}", tool_call_id=f"id{i}") for i in range(6)
        ]
        usage: dict = {}
        with patch(
            "retrieval_agent.api.dependencies.get_llm_generator",
            return_value=mock_llm,
        ):
            result = await judge_response(
                messages=[HumanMessage(content="q"), *heavy],
                final_answer="answer",
                usage_out=usage,
                tool_rounds=1,
                tool_output_metas=[self._STRONG_META],
            )

        assert result is not None
        assert captured["model"] == "vertex_ai/gemini-2.5-flash"
        assert usage["downgrade_reason"] == "overflow"
