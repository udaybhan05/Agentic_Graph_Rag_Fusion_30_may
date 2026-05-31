"""Integration tests for the parallel judge inside ``finalize_node``.

Covers the full observable matrix of confidence-source priorities:

1. Judge succeeds → its verdict overrides both deterministic synthesis
   and any agent self-report envelope; ``execution.confidence_source``
   is ``"judge"``.
2. Judge times out → deterministic fallback wins and
   ``execution.confidence_source`` is ``"deterministic"`` (or
   ``"envelope"`` if the agent emitted a valid ``<agent_metadata>``
   trailer; see :class:`TestAgentMetadataEnvelope`).
3. Judge raises → deterministic / envelope fallback wins (no exception
   bubbles up).
4. Agent self-report envelope paths (018 §5.4): valid envelope +
   disabled/erroring judge → ``"envelope"``; malformed envelope →
   ``"deterministic"``.

These tests stay fast by mocking the ``judge_response`` coroutine
directly (no real LLM call), but exercise the full ``finalize_node``
control flow including the ``asyncio.wait_for`` await at step 10 and
the ``parse_agent_metadata`` call at step 3b.
"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import patch

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from retrieval_agent.core.config import JudgeConfig
from retrieval_agent.graph.nodes.finalize import finalize_node
from retrieval_agent.graph.nodes.judge import JudgeVerdict


def _state_with_grounded_answer() -> dict:
    """Realistic state: one tool round, sourced answer, no metadata tag."""
    return {
        "messages": [
            HumanMessage(content="What's the Java rate in NL?"),
            AIMessage(
                content="",
                tool_calls=[{"id": "t1", "name": "sql_search", "args": {"query": "java NL"}}],
            ),
            ToolMessage(content="Java backend NL: €750/day", name="sql_search", tool_call_id="t1"),
            AIMessage(content="The Java rate in NL is €750/day [1]."),
        ],
        "tool_rounds": 1,
        "errors": [],
        "tool_output_metas": [],
        "_graph_start_time": time.monotonic() - 0.5,
        "_tool_latency_ms": 100,
        "user_context": {},
        "tools": [],
    }


@pytest.fixture
def silenced_attrs():
    """Capture span attributes without writing to a real Phoenix span."""
    captured: dict = {}

    def capture(_node, **kwargs):
        captured.update(kwargs)

    with patch("retrieval_agent.graph.nodes.finalize.add_node_attributes", side_effect=capture):
        yield captured


@pytest.fixture
def enabled_judge_cfg():
    """Force the judge ON so finalize fires the parallel task."""
    cfg = JudgeConfig(
        enabled=True,
        model="vertex_ai/gemini-2.5-pro",
        temperature=0.0,
        timeout_ms=2500,
        max_chars_per_tool_result=500,
        max_tool_results=4,
    )
    with patch("retrieval_agent.graph.nodes.finalize.get_judge_config", return_value=cfg):
        yield cfg


class TestParallelJudgeIntegration:
    @pytest.mark.asyncio
    async def test_judge_verdict_overrides_deterministic(
        self, enabled_judge_cfg, silenced_attrs
    ) -> None:
        """When the judge succeeds, its verdict drives the meta + span."""
        verdict = JudgeVerdict(
            confidence="high",
            grounding="fully_grounded",
            reasoning="Cited [1] from sql_search.",
        )

        async def fake_judge(**_kwargs):
            return verdict

        with patch("retrieval_agent.graph.nodes.judge.judge_response", side_effect=fake_judge):
            result = await finalize_node(_state_with_grounded_answer(), config={})

        meta = result["execution_meta"]
        # Deterministic fallback for this state would be ``medium`` /
        # ``partial``.  Verdict must replace both.
        assert meta["confidence"] == "high"
        assert meta["grounding"] == "fully_grounded"
        assert meta["confidence_reason"] == "Cited [1] from sql_search."
        assert silenced_attrs["execution.confidence_source"] == "judge"
        assert silenced_attrs["judge.enabled"] is True

    @pytest.mark.asyncio
    async def test_judge_timeout_falls_back_to_deterministic(
        self, enabled_judge_cfg, silenced_attrs
    ) -> None:
        """A judge call that exceeds ``timeout_ms`` MUST not stall finalize."""

        async def slow_judge(**_kwargs):
            await asyncio.sleep(5)  # > timeout_ms below
            return JudgeVerdict(confidence="high", grounding="fully_grounded", reasoning="x")

        # Use the minimum allowed timeout (200ms) so the test runs fast.
        tight_cfg = JudgeConfig(
            enabled=True,
            model="vertex_ai/gemini-2.5-pro",
            timeout_ms=200,
            max_chars_per_tool_result=500,
            max_tool_results=4,
        )
        with (
            patch(
                "retrieval_agent.graph.nodes.finalize.get_judge_config",
                return_value=tight_cfg,
            ),
            patch(
                "retrieval_agent.graph.nodes.judge.judge_response",
                side_effect=slow_judge,
            ),
        ):
            result = await finalize_node(_state_with_grounded_answer(), config={})

        meta = result["execution_meta"]
        # Deterministic fallback for sourced-answer / 1-round / no-tag.
        assert meta["confidence"] == "medium"
        assert meta["grounding"] == "partial"
        assert silenced_attrs["execution.confidence_source"] == "deterministic"

    @pytest.mark.asyncio
    async def test_judge_timeout_retries_fallback_model_when_configured(
        self, silenced_attrs
    ) -> None:
        """Timeout against primary MUST retry once against fallback_model
        before surrendering to the deterministic path. Pins the prod cliff
        seen on correlation 035afc72-... where Pro hit timeout but Flash
        would have landed in 3-6s."""
        call_log: list[str] = []

        async def slow_then_fast(*, force_model: str | None = None, **_kwargs):
            if force_model is None:
                call_log.append("primary")
                await asyncio.sleep(5)  # > primary timeout
                return JudgeVerdict(confidence="high", grounding="fully_grounded", reasoning="x")
            call_log.append(f"fallback:{force_model}")
            return JudgeVerdict(
                confidence="high",
                grounding="fully_grounded",
                reasoning="Fallback Flash verdict.",
            )

        cfg = JudgeConfig(
            enabled=True,
            model="vertex_ai/gemini-2.5-pro",
            fallback_model="vertex_ai/gemini-2.5-flash",
            timeout_ms=200,
            max_chars_per_tool_result=500,
            max_tool_results=4,
        )
        with (
            patch(
                "retrieval_agent.graph.nodes.finalize.get_judge_config",
                return_value=cfg,
            ),
            patch(
                "retrieval_agent.graph.nodes.judge.judge_response",
                side_effect=slow_then_fast,
            ),
        ):
            result = await finalize_node(_state_with_grounded_answer(), config={})

        meta = result["execution_meta"]
        assert meta["confidence"] == "high"
        assert meta["grounding"] == "fully_grounded"
        assert meta["confidence_reason"] == "Fallback Flash verdict."
        assert silenced_attrs["execution.confidence_source"] == "judge"
        # Both calls fired in order: primary timed out, fallback landed.
        assert call_log[0] == "primary"
        assert call_log[1] == "fallback:vertex_ai/gemini-2.5-flash"

    @pytest.mark.asyncio
    async def test_judge_timeout_no_fallback_falls_back_to_deterministic(
        self, enabled_judge_cfg, silenced_attrs
    ) -> None:
        """When fallback_model is empty, timeout MUST still degrade to
        deterministic — no infinite-loop retry, no spurious fallback call."""

        async def slow_judge(**_kwargs):
            await asyncio.sleep(5)
            return JudgeVerdict(confidence="high", grounding="fully_grounded", reasoning="x")

        cfg = JudgeConfig(
            enabled=True,
            model="vertex_ai/gemini-2.5-pro",
            fallback_model="",  # explicitly disabled
            timeout_ms=200,
            max_chars_per_tool_result=500,
            max_tool_results=4,
        )
        with (
            patch(
                "retrieval_agent.graph.nodes.finalize.get_judge_config",
                return_value=cfg,
            ),
            patch(
                "retrieval_agent.graph.nodes.judge.judge_response",
                side_effect=slow_judge,
            ),
        ):
            result = await finalize_node(_state_with_grounded_answer(), config={})

        meta = result["execution_meta"]
        assert meta["confidence"] == "medium"
        assert silenced_attrs["execution.confidence_source"] == "deterministic"

    @pytest.mark.asyncio
    async def test_judge_exception_falls_back_to_deterministic(
        self, enabled_judge_cfg, silenced_attrs
    ) -> None:
        """A raised exception in the judge MUST be swallowed by finalize."""

        async def crashing_judge(**_kwargs):
            raise RuntimeError("provider 5xx")

        with patch("retrieval_agent.graph.nodes.judge.judge_response", side_effect=crashing_judge):
            result = await finalize_node(_state_with_grounded_answer(), config={})

        meta = result["execution_meta"]
        assert meta["confidence"] == "medium"
        assert meta["grounding"] == "partial"
        assert silenced_attrs["execution.confidence_source"] == "deterministic"

    @pytest.mark.asyncio
    async def test_judge_disabled_skips_task(self, silenced_attrs) -> None:
        """When the judge is disabled we never even build the task."""
        with patch(
            "retrieval_agent.graph.nodes.finalize.get_judge_config",
            return_value=JudgeConfig(enabled=False),
        ):
            result = await finalize_node(_state_with_grounded_answer(), config={})

        meta = result["execution_meta"]
        assert silenced_attrs["execution.confidence_source"] == "deterministic"
        assert silenced_attrs["judge.enabled"] is False
        assert silenced_attrs["judge.model"] == ""
        # Deterministic value for this state.
        assert meta["confidence"] == "medium"

    @pytest.mark.asyncio
    async def test_judge_skipped_for_empty_final_answer(
        self, enabled_judge_cfg, silenced_attrs
    ) -> None:
        """Empty final answer → no judge call → deterministic ``unknown``."""
        state = {
            "messages": [HumanMessage(content="hi")],
            "tool_rounds": 0,
            "errors": [],
            "tool_output_metas": [],
            "_graph_start_time": time.monotonic() - 0.1,
            "_tool_latency_ms": 0,
            "user_context": {},
            "tools": [],
        }

        async def boom(**_kwargs):
            raise AssertionError("judge must not be called for empty answer")

        with patch("retrieval_agent.graph.nodes.judge.judge_response", side_effect=boom):
            result = await finalize_node(state, config={})

        meta = result["execution_meta"]
        assert meta["confidence"] == "unknown"
        assert silenced_attrs["execution.confidence_source"] == "deterministic"
        assert silenced_attrs["judge.ran"] is False
        assert silenced_attrs["judge.skip_reason"] == "no_final_answer"

    @pytest.mark.asyncio
    async def test_judge_skipped_for_conversational_gate(
        self, enabled_judge_cfg, silenced_attrs
    ) -> None:
        """Conversational-gate turns skip the judge and get ``high`` / ``not_applicable``."""
        state = {
            "messages": [
                HumanMessage(content="hi"),
                AIMessage(content="Hello! How can I help you today?"),
            ],
            "tool_rounds": 0,
            "errors": [],
            "tool_output_metas": [],
            "_graph_start_time": time.monotonic() - 0.1,
            "_tool_latency_ms": 0,
            "user_context": {},
            "tools": [],
            "gate_classification": "conversational",
        }

        async def boom(**_kwargs):
            raise AssertionError("judge must not be called on conversational turns")

        with patch("retrieval_agent.graph.nodes.judge.judge_response", side_effect=boom):
            result = await finalize_node(state, config={})

        meta = result["execution_meta"]
        assert meta["confidence"] == "high"
        assert meta["grounding"] == "not_applicable"
        assert meta["intent_type"] == "conversational"
        assert silenced_attrs["execution.confidence_source"] == "deterministic"
        assert silenced_attrs["judge.ran"] is False
        assert silenced_attrs["judge.skip_reason"] == "conversational_gate"
        assert silenced_attrs["gate.classification"] == "conversational"

    @pytest.mark.asyncio
    async def test_judge_skipped_for_zero_tool_rounds(
        self, enabled_judge_cfg, silenced_attrs
    ) -> None:
        """Substantive turns with zero tool rounds also skip the judge.

        Direct-response flow (e.g. creative completion with no retrieval)
        shouldn't pay for grounding judgment — there are no sources to
        ground against.
        """
        state = {
            "messages": [
                HumanMessage(content="Write me a haiku about spring."),
                AIMessage(
                    content=(
                        "Cherry petals drift —\nSoft wind stirs the waking earth;\nA new season sings."
                    )
                ),
            ],
            "tool_rounds": 0,
            "errors": [],
            "tool_output_metas": [],
            "_graph_start_time": time.monotonic() - 0.1,
            "_tool_latency_ms": 0,
            "user_context": {},
            "tools": [],
            "gate_classification": "substantive",
        }

        async def boom(**_kwargs):
            raise AssertionError("judge must not be called with zero tool rounds")

        with patch("retrieval_agent.graph.nodes.judge.judge_response", side_effect=boom):
            result = await finalize_node(state, config={})

        meta = result["execution_meta"]
        assert meta["confidence"] == "medium"
        assert meta["grounding"] == "not_applicable"
        assert silenced_attrs["execution.confidence_source"] == "deterministic"
        assert silenced_attrs["judge.ran"] is False
        assert silenced_attrs["judge.skip_reason"] == "no_tool_rounds"


def _state_with_envelope_answer(envelope: str) -> dict:
    """State where the final AIMessage carries the ``<agent_metadata>`` trailer.

    The envelope string is literal so tests can exercise malformed /
    partially-valid payloads too. Otherwise identical to
    :func:`_state_with_grounded_answer` (one sql_search round, one
    sourced citation).
    """
    return {
        "messages": [
            HumanMessage(content="What's the Java rate in NL?"),
            AIMessage(
                content="",
                tool_calls=[{"id": "t1", "name": "sql_search", "args": {"query": "java NL"}}],
            ),
            ToolMessage(content="Java backend NL: €750/day", name="sql_search", tool_call_id="t1"),
            AIMessage(content=f"The Java rate in NL is €750/day [1].\n\n{envelope}"),
        ],
        "tool_rounds": 1,
        "errors": [],
        "tool_output_metas": [],
        "_graph_start_time": time.monotonic() - 0.5,
        "_tool_latency_ms": 100,
        "user_context": {},
        "tools": [],
    }


_VALID_ENVELOPE = (
    "<agent_metadata>"
    "<confidence>high</confidence>"
    "<grounding>fully_grounded</grounding>"
    "<reasoning>Quoted the rate line verbatim from tool[1].</reasoning>"
    "</agent_metadata>"
)


class TestAgentMetadataEnvelope:
    """018 §5.4 — the re-enabled self-report trailer has four observable
    paths that must all produce the right ``confidence_source`` value so
    Phoenix dashboards can distinguish the envelope from a judge verdict
    or deterministic synthesis."""

    @pytest.mark.asyncio
    async def test_envelope_honoured_when_judge_disabled(self, silenced_attrs) -> None:
        """Judge OFF + valid envelope → ``source = "envelope"`` with
        envelope values (not synthetic fallback). Keeps the self-report
        observable on cheap / judge-disabled deployments."""
        with patch(
            "retrieval_agent.graph.nodes.finalize.get_judge_config",
            return_value=JudgeConfig(enabled=False),
        ):
            result = await finalize_node(_state_with_envelope_answer(_VALID_ENVELOPE), config={})

        meta = result["execution_meta"]
        assert meta["confidence"] == "high"
        assert meta["grounding"] == "fully_grounded"
        assert meta["confidence_reason"] == "Quoted the rate line verbatim from tool[1]."
        assert silenced_attrs["execution.confidence_source"] == "envelope"
        assert silenced_attrs["judge.ran"] is False

    @pytest.mark.asyncio
    async def test_judge_verdict_still_wins_over_envelope(
        self, enabled_judge_cfg, silenced_attrs
    ) -> None:
        """Judge + envelope both present → judge wins. The judge is a
        downstream check on the agent's own self-report, so when both
        signals exist the judge's neutral third-party verdict is the
        source of truth for KPI dashboards."""
        judge_verdict = JudgeVerdict(
            confidence="medium",
            grounding="partial",
            reasoning="Only one source; rate value not cross-checked.",
        )

        async def fake_judge(**_kwargs):
            return judge_verdict

        with patch("retrieval_agent.graph.nodes.judge.judge_response", side_effect=fake_judge):
            result = await finalize_node(_state_with_envelope_answer(_VALID_ENVELOPE), config={})

        meta = result["execution_meta"]
        # Judge downgrades the envelope's "high" to "medium".
        assert meta["confidence"] == "medium"
        assert meta["grounding"] == "partial"
        assert silenced_attrs["execution.confidence_source"] == "judge"

    @pytest.mark.asyncio
    async def test_envelope_wins_when_judge_errors(self, enabled_judge_cfg, silenced_attrs) -> None:
        """Judge exception + valid envelope → envelope values still reach
        Phoenix, labelled ``source = "envelope"``. Without this the
        self-report would silently turn into deterministic synthesis
        whenever the judge provider hiccups."""

        async def crashing_judge(**_kwargs):
            raise RuntimeError("provider 5xx")

        with patch("retrieval_agent.graph.nodes.judge.judge_response", side_effect=crashing_judge):
            result = await finalize_node(_state_with_envelope_answer(_VALID_ENVELOPE), config={})

        meta = result["execution_meta"]
        assert meta["confidence"] == "high"
        assert meta["grounding"] == "fully_grounded"
        assert silenced_attrs["execution.confidence_source"] == "envelope"
        assert silenced_attrs["judge.ran"] is False

    @pytest.mark.asyncio
    async def test_malformed_envelope_falls_through_to_deterministic(self, silenced_attrs) -> None:
        """Tag opened but payload invalid (missing grounding, bad enum) →
        parser treats it as absent, ``source = "deterministic"``. We do
        NOT want to silently promote a malformed self-report."""
        malformed = "<agent_metadata><confidence>sortaHigh</confidence></agent_metadata>"
        with patch(
            "retrieval_agent.graph.nodes.finalize.get_judge_config",
            return_value=JudgeConfig(enabled=False),
        ):
            result = await finalize_node(_state_with_envelope_answer(malformed), config={})

        meta = result["execution_meta"]
        # Deterministic fallback for one-round-with-sources is medium/partial.
        assert meta["confidence"] == "medium"
        assert meta["grounding"] == "partial"
        assert silenced_attrs["execution.confidence_source"] == "deterministic"
