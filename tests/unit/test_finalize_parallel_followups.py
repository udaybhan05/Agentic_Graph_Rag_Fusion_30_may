"""Integration tests for the parallel follow-ups generator inside ``finalize_node``.

Mirrors :mod:`test_finalize_parallel_judge`. Covers the gating table
(disabled, empty answer, conversational, zero rounds, clarification
pending, errors present) plus the success, timeout and exception paths,
and asserts the ``suggested_followups`` state update plus the Phoenix
span attributes.

Every failure mode must return ``suggested_followups=[]`` — the generator
is additive; it MUST NEVER break finalize.
"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import patch

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from retrieval_agent.core.config import FollowupsConfig, JudgeConfig
from retrieval_agent.graph.nodes.finalize import finalize_node


def _state_with_grounded_answer() -> dict:
    """Substantive tool-using turn with a clear final answer."""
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


def _state_with_clarification_call() -> dict:
    """Turn where the agent called ``request_clarification`` — skip suggestions."""
    return {
        "messages": [
            HumanMessage(content="What rates do you know?"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "c1",
                        "name": "request_clarification",
                        "args": {"question": "Which stack?", "options": ["Java", "Python"]},
                    }
                ],
            ),
            ToolMessage(
                content='{"type":"clarification_request"}',
                name="request_clarification",
                tool_call_id="c1",
            ),
            AIMessage(content="Pick one of the options above."),
        ],
        "tool_rounds": 1,
        "errors": [],
        "tool_output_metas": [],
        "_graph_start_time": time.monotonic() - 0.3,
        "_tool_latency_ms": 10,
        "user_context": {},
        "tools": [],
    }


@pytest.fixture
def silenced_attrs():
    captured: dict = {}

    def capture(_node, **kwargs):
        captured.update(kwargs)

    with patch("retrieval_agent.graph.nodes.finalize.add_node_attributes", side_effect=capture):
        yield captured


@pytest.fixture
def judge_disabled():
    """Neutralise the judge so the tests focus purely on followups."""
    with patch(
        "retrieval_agent.graph.nodes.finalize.get_judge_config",
        return_value=JudgeConfig(enabled=False),
    ):
        yield


@pytest.fixture
def followups_cfg_on():
    cfg = FollowupsConfig(
        enabled=True,
        model="vertex_ai/gemini-2.5-flash",
        temperature=0.4,
        timeout_ms=2500,
        max_chars_per_tool_result=500,
        max_tool_results=4,
        max_prompt_chars=10_000,
        overflow_min_chars_per_tool_result=200,
        fallback_model="",
    )
    with patch("retrieval_agent.graph.nodes.finalize.get_followups_config", return_value=cfg):
        yield cfg


class TestFollowupsDispatch:
    """Success + failure paths for the parallel generator dispatch."""

    @pytest.mark.asyncio
    async def test_success_writes_suggestions_to_state(
        self, judge_disabled, followups_cfg_on, silenced_attrs
    ):
        async def fake_gen(**_kwargs):
            return ["What about Germany?", "Python rate in NL?"]

        with patch(
            "retrieval_agent.graph.nodes.followups.generate_followups",
            side_effect=fake_gen,
        ):
            result = await finalize_node(_state_with_grounded_answer(), config={})

        assert result["suggested_followups"] == ["What about Germany?", "Python rate in NL?"]
        assert silenced_attrs["followups.ran"] is True
        assert silenced_attrs["followups.count"] == 2
        assert silenced_attrs["followups.skip_reason"] == ""

    @pytest.mark.asyncio
    async def test_timeout_yields_empty_list(
        self, judge_disabled, followups_cfg_on, silenced_attrs
    ):
        async def slow_gen(**_kwargs):
            await asyncio.sleep(5)
            return ["a?", "b?"]

        tight = FollowupsConfig(enabled=True, timeout_ms=200)
        with (
            patch(
                "retrieval_agent.graph.nodes.finalize.get_followups_config",
                return_value=tight,
            ),
            patch(
                "retrieval_agent.graph.nodes.followups.generate_followups",
                side_effect=slow_gen,
            ),
        ):
            result = await finalize_node(_state_with_grounded_answer(), config={})

        assert result["suggested_followups"] == []
        assert silenced_attrs["followups.ran"] is False
        assert silenced_attrs["followups.skip_reason"] == "timeout"

    @pytest.mark.asyncio
    async def test_exception_yields_empty_list(
        self, judge_disabled, followups_cfg_on, silenced_attrs
    ):
        async def crashing_gen(**_kwargs):
            raise RuntimeError("provider 5xx")

        with patch(
            "retrieval_agent.graph.nodes.followups.generate_followups",
            side_effect=crashing_gen,
        ):
            result = await finalize_node(_state_with_grounded_answer(), config={})

        assert result["suggested_followups"] == []
        assert silenced_attrs["followups.ran"] is False
        assert silenced_attrs["followups.skip_reason"] == "exception"


class TestFollowupsGating:
    """Deterministic skip-table. Each branch must not even build a task."""

    @pytest.mark.asyncio
    async def test_disabled_skips(self, judge_disabled, silenced_attrs):
        with patch(
            "retrieval_agent.graph.nodes.finalize.get_followups_config",
            return_value=FollowupsConfig(enabled=False),
        ):
            result = await finalize_node(_state_with_grounded_answer(), config={})

        assert result["suggested_followups"] == []
        assert silenced_attrs["followups.skip_reason"] == "disabled"
        assert silenced_attrs["followups.ran"] is False

    @pytest.mark.asyncio
    async def test_conversational_gate_skips(
        self, judge_disabled, followups_cfg_on, silenced_attrs
    ):
        state = {
            "messages": [
                HumanMessage(content="hi"),
                AIMessage(content="Hello! How can I help?"),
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
            raise AssertionError("must not be called on conversational turn")

        with patch(
            "retrieval_agent.graph.nodes.followups.generate_followups",
            side_effect=boom,
        ):
            result = await finalize_node(state, config={})

        assert result["suggested_followups"] == []
        assert silenced_attrs["followups.skip_reason"] == "conversational_gate"

    @pytest.mark.asyncio
    async def test_zero_tool_rounds_skips(self, judge_disabled, followups_cfg_on, silenced_attrs):
        state = {
            "messages": [
                HumanMessage(content="What time is it?"),
                AIMessage(content="I don't know without tools."),
            ],
            "tool_rounds": 0,
            "errors": [],
            "tool_output_metas": [],
            "_graph_start_time": time.monotonic() - 0.1,
            "_tool_latency_ms": 0,
            "user_context": {},
            "tools": [],
        }

        async def boom(**_kwargs):
            raise AssertionError("must not be called with zero tool rounds")

        with patch(
            "retrieval_agent.graph.nodes.followups.generate_followups",
            side_effect=boom,
        ):
            result = await finalize_node(state, config={})

        assert result["suggested_followups"] == []
        assert silenced_attrs["followups.skip_reason"] == "no_tool_rounds"

    @pytest.mark.asyncio
    async def test_clarification_pending_skips(
        self, judge_disabled, followups_cfg_on, silenced_attrs
    ):
        async def boom(**_kwargs):
            raise AssertionError("must not be called while clarification is pending")

        with patch(
            "retrieval_agent.graph.nodes.followups.generate_followups",
            side_effect=boom,
        ):
            result = await finalize_node(_state_with_clarification_call(), config={})

        assert result["suggested_followups"] == []
        assert silenced_attrs["followups.skip_reason"] == "clarification_pending"

    @pytest.mark.asyncio
    async def test_errors_present_skips(self, judge_disabled, followups_cfg_on, silenced_attrs):
        state = _state_with_grounded_answer()
        state["errors"] = ["retrieval_timeout"]

        async def boom(**_kwargs):
            raise AssertionError("must not be called when errors are present")

        with patch(
            "retrieval_agent.graph.nodes.followups.generate_followups",
            side_effect=boom,
        ):
            result = await finalize_node(state, config={})

        assert result["suggested_followups"] == []
        assert silenced_attrs["followups.skip_reason"] == "errors_present"

    @pytest.mark.asyncio
    async def test_empty_final_answer_skips(self, judge_disabled, followups_cfg_on, silenced_attrs):
        """No final-answer text → nothing to pivot off, skip generator."""
        state = _state_with_grounded_answer()
        # Replace the final AIMessage with an empty one.
        state["messages"] = state["messages"][:-1] + [AIMessage(content="")]

        async def boom(**_kwargs):
            raise AssertionError("must not be called on empty answer")

        with patch(
            "retrieval_agent.graph.nodes.followups.generate_followups",
            side_effect=boom,
        ):
            result = await finalize_node(state, config={})

        assert result["suggested_followups"] == []
        assert silenced_attrs["followups.skip_reason"] == "no_final_answer"
