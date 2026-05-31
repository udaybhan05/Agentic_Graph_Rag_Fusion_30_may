"""Spec 020 T025 — end-to-end HYBRID short-circuit → recovery flow.

Exercises the full ``tool_node_fn`` path with:
  - A realistic RetrievalState carrying ``turn_intent`` = HYBRID
  - A pending AIMessage with one-sided tool_calls (INTERNAL_KB only)
  - ``GRAPH__TURN_INTENT__FLAG_STATE=enforced``

The test asserts the short-circuit fires, the underlying ``ToolNode``
is NOT invoked, a corrective ``system_verifier`` message is emitted,
and ``execution_meta.lane_verifier_action`` reflects the action.

A subsequent call with both paradigms queued is asserted to execute
normally (the recovery round).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from retrieval_agent.graph.nodes.tool_node import (
    _SHORT_CIRCUIT_MARKER,
    _VERIFIER_MSG_NAME,
    tool_node_fn,
)
from retrieval_agent.tools.registry.models import ToolCategory, ToolMetadata


def _meta(tool_id: str, category: ToolCategory) -> MagicMock:
    md = ToolMetadata(
        id=tool_id,
        display_name=tool_id,
        category=category,
        description="integration-test",
        fallback_tools=[],
    )
    return MagicMock(metadata=md)


_REGISTRY_MAP = {
    "emagine_vector_search": _meta("emagine_vector_search", ToolCategory.RETRIEVAL),
    "emagine_sql_search": _meta("emagine_sql_search", ToolCategory.RETRIEVAL),
    "perplexity_search": _meta("perplexity_search", ToolCategory.WEB_SEARCH),
}


@pytest.fixture
def mock_registry_and_toolnode():
    """Patch the registry, _get_tool_node, and config surfaces.

    Mock ``_get_tool_node`` so we can detect whether underlying
    execution happened (for HYBRID short-circuit it must NOT run).
    """
    fake_registry = MagicMock()
    fake_registry.get = lambda tid: _REGISTRY_MAP.get(tid)

    # Mock ToolNode.ainvoke — default returns a synthetic ToolMessage
    fake_toolnode = MagicMock()
    fake_toolnode.ainvoke = AsyncMock(
        return_value={
            "messages": [
                ToolMessage(
                    content='[{"id": "doc1", "content": "result from internal kb"}]',
                    tool_call_id="call-1",
                    name="emagine_vector_search",
                )
            ]
        }
    )

    with (
        patch(
            "retrieval_agent.graph.nodes.tool_node.get_tool_registry",
            return_value=fake_registry,
        ),
        patch(
            "retrieval_agent.graph.nodes.tool_node._get_tool_node",
            return_value=fake_toolnode,
        ),
        patch(
            "retrieval_agent.graph.nodes.tool_node.add_node_attributes",
            lambda *a, **kw: None,
        ),
        patch(
            "retrieval_agent.graph.nodes.tool_node.capture_current_span",
            lambda: None,
        ),
        patch(
            "retrieval_agent.graph.nodes.tool_node.set_current_user_id",
            lambda *a, **kw: None,
        ),
        patch(
            "retrieval_agent.graph.nodes.tool_node.set_personal_rag_doc_ids",
            lambda *a, **kw: None,
        ),
        patch(
            "retrieval_agent.core.config.get_graph_config",
            return_value=MagicMock(
                turn_intent=MagicMock(
                    flag_state="enforced",
                    vocabulary_token_cap=80,
                    short_circuit_confidence_floor=0.7,
                )
            ),
        ),
    ):
        yield fake_toolnode


def _hybrid_state(tool_calls_names: list[str]) -> dict:
    """Construct a RetrievalState ready for tool_node_fn."""
    tool_calls = [
        {"id": f"call-{i}", "name": name, "args": {"query": "test"}}
        for i, name in enumerate(tool_calls_names)
    ]
    return {
        "query": "Any news about emagine?",
        "messages": [
            HumanMessage(content="Any news about emagine?"),
            AIMessage(content="", tool_calls=tool_calls),
        ],
        "user_context": {},
        "tools": [
            {"name": "emagine_vector_search"},
            {"name": "emagine_sql_search"},
            {"name": "perplexity_search"},
        ],
        "ag_ui": {},
        "documents": [],
        "tool_output_metas": [],
        "execution_meta": {},
        "turn_intent": {
            "lane": "HYBRID",
            "lane_confidence": 0.9,
            "reasoning": "internal entity + news",
            "internal_entity_evidence": ["emagine"],
            "external_signal_evidence": ["news"],
            "confidence_below_floor": False,
        },
    }


@pytest.mark.asyncio
@pytest.mark.integration
async def test_hybrid_missing_web_triggers_short_circuit(mock_registry_and_toolnode):
    """Round 1 — agent queues only internal; verifier short-circuits."""
    state = _hybrid_state(["emagine_vector_search"])

    result = await tool_node_fn(state)

    # Tool execution MUST NOT have run on the short-circuit path
    mock_registry_and_toolnode.ainvoke.assert_not_called()

    # Result contains exactly one SystemMessage with the short-circuit marker
    msgs = result["messages"]
    assert len(msgs) == 1
    sm = msgs[0]
    assert isinstance(sm, SystemMessage)
    assert sm.name == _VERIFIER_MSG_NAME
    assert _SHORT_CIRCUIT_MARKER in sm.content
    assert "WEB" in sm.content
    assert "emagine" in sm.content

    # execution_meta carries the verifier action label
    action = result["execution_meta"]["lane_verifier_action"]
    assert action.startswith("short_circuit_hybrid_missing_")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_hybrid_both_paradigms_executes(mock_registry_and_toolnode):
    """Round 2 — recovery: both paradigms queued, tool execution proceeds."""
    state = _hybrid_state(["emagine_vector_search", "perplexity_search"])

    result = await tool_node_fn(state)

    # Tool execution DID run
    mock_registry_and_toolnode.ainvoke.assert_awaited_once()

    # No short-circuit verifier message
    verifier_messages = [
        m
        for m in result["messages"]
        if isinstance(m, SystemMessage) and getattr(m, "name", "") == _VERIFIER_MSG_NAME
    ]
    assert verifier_messages == []

    # execution_meta records pass
    assert result["execution_meta"]["lane_verifier_action"].startswith("pass")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_hybrid_doom_loop_abandons_after_one_short_circuit(
    mock_registry_and_toolnode,
):
    """FR-010 — second HYBRID mismatch in the same turn passes through."""
    state = _hybrid_state(["emagine_vector_search"])
    # Inject a prior short-circuit SystemMessage to simulate round 1
    state["messages"].insert(
        1,
        SystemMessage(
            content=f"{_SHORT_CIRCUIT_MARKER}\n\nDeclared lane: HYBRID",
            name=_VERIFIER_MSG_NAME,
        ),
    )

    result = await tool_node_fn(state)

    # Second mismatch should PASS through — ToolNode runs
    mock_registry_and_toolnode.ainvoke.assert_awaited_once()
    assert result["execution_meta"]["lane_verifier_action"] == "pass_hybrid_loop_abandoned"
    assert result["execution_meta"].get("hybrid_recovery_failed") is True
