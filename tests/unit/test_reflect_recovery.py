"""Unit tests for the deterministic reflect_node (Spec 017).

After Spec 017 the reflect node has no LLM call — it deterministically
injects a checkpoint System/Human message summarising tool execution so
the agent can reason about the next iteration.
"""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from retrieval_agent.graph.nodes.reflect import CHECKPOINT_MSG_NAME


def _make_reflect_state(
    tool_results: list[tuple[str, str]] | None = None,
    extra_messages: list | None = None,
) -> dict:
    messages = list(extra_messages or [])
    messages.append(
        AIMessage(
            content="Calling tools",
            tool_calls=[
                {"id": f"tc_{i}", "name": name, "args": {}}
                for i, (name, _) in enumerate(tool_results or [])
            ],
        ),
    )
    for i, (name, content) in enumerate(tool_results or []):
        messages.append(ToolMessage(content=content, name=name, tool_call_id=f"tc_{i}"))

    return {
        "messages": messages,
        "tool_output_metas": [],
        "tool_rounds": 1,
    }


@pytest.fixture
def _suppress_zero_cost(monkeypatch):
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.reflect._get_zero_cost_tools",
        lambda: set(),
    )
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.reflect._get_max_rounds",
        lambda: 5,
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("_suppress_zero_cost")
class TestDeterministicCheckpoint:
    async def test_emits_checkpoint_with_tool_results(self):
        from retrieval_agent.graph.nodes.reflect import reflect_node

        state = _make_reflect_state([("emagine_sql_search", "rate data here")])
        result = await reflect_node(state)

        assert "messages" in result
        checkpoint = result["messages"][0]
        assert checkpoint.name == CHECKPOINT_MSG_NAME
        assert "CHECKPOINT" in checkpoint.content or "checkpoint" in checkpoint.content.lower()

    async def test_no_tool_results_returns_empty_dict(self):
        from retrieval_agent.graph.nodes.reflect import reflect_node

        state = {"messages": [HumanMessage(content="hello")], "tool_output_metas": []}
        result = await reflect_node(state)
        assert result == {}

    async def test_checkpoint_includes_remaining_budget(self):
        from retrieval_agent.graph.nodes.reflect import reflect_node

        state = _make_reflect_state([("emagine_sql_search", "data")])
        state["tool_rounds"] = 2
        result = await reflect_node(state)

        checkpoint = result["messages"][0].content
        # Deterministic checkpoint must mention remaining iterations / budget
        assert "round" in checkpoint.lower() or "iteration" in checkpoint.lower() or "budget" in checkpoint.lower()
