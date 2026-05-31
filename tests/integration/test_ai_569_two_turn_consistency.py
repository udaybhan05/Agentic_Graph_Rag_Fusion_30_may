"""Regression: AI-569 two-turn annual-report consistency.

This test validates the canonical ticket flow in one conversation:
1) "Send me the last annual report."
2) "Send me annual report 2025."

It runs the real graph loop (agent -> tools -> reflect -> agent) with
deterministic test doubles for the gate/LLM boundary, so it does not
depend on live AKB or provider credentials.
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.types import Command

from retrieval_agent.graph.retrieval_graph import compile_retrieval_graph
from retrieval_agent.graph.state import create_initial_state
from retrieval_agent.tools.registry import ToolCategory, ToolMetadata, ToolRegistry

pytestmark = pytest.mark.integration


class _DeterministicChatModel:
    """Test double for ChatLiteLLM used by agent_node.

    Behavior:
    - Before tool output in a turn: always request inventory tool.
    - After inventory output: answer from inventory evidence only.
    """

    def __init__(self, *_args: Any, **_kwargs: Any) -> None:
        self._tools: list[Any] = []

    def bind_tools(self, tools: list[Any]) -> "_DeterministicChatModel":
        self._tools = tools
        return self

    async def ainvoke(self, messages: list[Any], config: Any | None = None) -> AIMessage:
        del config
        last_human_idx = max(
            (idx for idx, msg in enumerate(messages) if isinstance(msg, HumanMessage)),
            default=-1,
        )
        last_human = messages[last_human_idx] if last_human_idx >= 0 else None
        turn_messages = messages[last_human_idx + 1 :] if last_human_idx >= 0 else messages
        tool_msgs = [msg for msg in turn_messages if isinstance(msg, ToolMessage)]

        if not tool_msgs:
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "inventory-1",
                        "name": "emagine_inventory_search",
                        "args": {"category": "annual_reports", "limit": 20},
                    }
                ],
            )

        inventory_text = str(tool_msgs[-1].content)
        years = [int(y) for y in re.findall(r"Annual_Report_(20\d{2})", inventory_text)]
        latest = max(years) if years else None

        user_text = str(getattr(last_human, "content", "") or "")
        requested_match = re.search(r"\b(20\d{2})\b", user_text)
        requested_year = int(requested_match.group(1)) if requested_match else None

        if latest is None:
            answer = "I could not find annual reports in the current inventory."
        elif requested_year and requested_year > latest:
            answer = (
                f"There is no {requested_year} annual report in the knowledge base yet. "
                f"The latest available annual report is {latest}."
            )
        else:
            answer = f"The latest available annual report is {latest}."

        return AIMessage(content=answer)


def _build_registry() -> ToolRegistry:
    registry = ToolRegistry()

    @tool("emagine_inventory_search")
    def emagine_inventory_search(
        category: str,
        limit: int = 20,
        sort_by: str = "processed_timestamp",
        sort_order: str = "desc",
    ) -> str:
        """Return a fixed inventory with 2024 and 2023 documents."""
        del category, limit, sort_by, sort_order
        # Intentionally include "2025 strategy" in 2024 doc title context
        # to emulate prompt-anchoring traps from chunk text.
        return (
            "Inventory for category 'annual_reports' (domain: emagine).\n\n"
            "[1] Filename: Annual_Report_2024.pdf (includes section: 2025 strategy) | "
            "ProcessedAt: 2024-12-15T10:00:00Z | DocumentId: doc-2024\n"
            "[2] Filename: Annual_Report_2023.pdf | "
            "ProcessedAt: 2023-12-12T09:00:00Z | DocumentId: doc-2023"
        )

    registry.register(
        emagine_inventory_search,
        ToolMetadata(
            id="emagine_inventory_search",
            display_name="Emagine Inventory Search",
            category=ToolCategory.RETRIEVAL,
            description="List documents by category and recency.",
            domain="emagine",
            internal=True,
        ),
    )
    registry.mark_initialized()
    return registry


def _latest_claim_year(answer: str) -> int | None:
    match = re.search(r"(latest|most recent)[^.\n]*?(20\d{2})", answer, flags=re.IGNORECASE)
    return int(match.group(2)) if match else None


def _last_final_ai(messages: list[Any]) -> AIMessage:
    for msg in reversed(messages):
        if isinstance(msg, AIMessage) and not getattr(msg, "tool_calls", None):
            return msg
    raise AssertionError("No final AI message found")


@pytest.mark.asyncio
async def test_ai_569_two_turn_consistency(monkeypatch: pytest.MonkeyPatch) -> None:
    registry = _build_registry()

    async def _gate_to_agent(_state: dict[str, Any]) -> Command:
        return Command(goto="agent", update={})

    async def _finalize_noop(_state: dict[str, Any]) -> dict[str, Any]:
        return {}

    monkeypatch.setattr("retrieval_agent.graph.nodes.agent.ChatLiteLLM", _DeterministicChatModel)
    monkeypatch.setattr(
        "retrieval_agent.graph.retrieval_graph.conversational_gate_node",
        _gate_to_agent,
    )
    monkeypatch.setattr("retrieval_agent.graph.retrieval_graph.finalize_node", _finalize_noop)
    monkeypatch.setattr("retrieval_agent.graph.nodes.agent.get_tool_registry", lambda: registry)
    monkeypatch.setattr("retrieval_agent.graph.nodes.tool_node.get_tool_registry", lambda: registry)

    graph = compile_retrieval_graph(use_memory=False)

    turn1 = create_initial_state("Send me the last annual report.")
    turn1["tools"] = [{"name": "emagine_inventory_search", "enabled": True}]
    turn1["user_context"] = {"user_id": "test-user"}

    out1 = await graph.ainvoke(turn1, config={"configurable": {"thread_id": "ai-569-canonical"}})
    answer1 = str(_last_final_ai(out1["messages"]).content)
    latest1 = _latest_claim_year(answer1)

    assert "2024" in answer1, f"turn 1 should identify 2024 as latest; got: {answer1!r}"

    turn2 = create_initial_state("Send me annual report 2025.")
    turn2["messages"] = out1["messages"] + [HumanMessage(content="Send me annual report 2025.")]
    turn2["tools"] = [{"name": "emagine_inventory_search", "enabled": True}]
    turn2["user_context"] = {"user_id": "test-user"}

    out2 = await graph.ainvoke(turn2, config={"configurable": {"thread_id": "ai-569-canonical"}})
    answer2 = str(_last_final_ai(out2["messages"]).content)
    latest2 = _latest_claim_year(answer2)

    assert "2024" in answer2, f"turn 2 must keep 2024 as latest; got: {answer2!r}"
    assert (
        "no 2025" in answer2.lower()
        or "not available" in answer2.lower()
        or "does not exist" in answer2.lower()
    ), f"turn 2 must state 2025 is unavailable; got: {answer2!r}"
    assert "latest available annual report is 2023" not in answer2.lower()
    assert latest1 == latest2 == 2024, (
        f"latest-year claim must match across turns and remain 2024: "
        f"{latest1!r} != {latest2!r}"
    )
