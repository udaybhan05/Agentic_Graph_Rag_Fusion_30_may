"""Spec 020 T045 — end-to-end lane observability under guided mode.

Drives a HYBRID probe through the real ``tool_node_fn`` + ``finalize_node``
pair (with the LLM-bound boundary mocked) and asserts the finalize span
carries the full attribute catalogue from
``specs/020-tool-lane-selection/contracts/observability-attributes.md``.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from retrieval_agent.tools.registry.models import ToolCategory, ToolMetadata


def _make_md(tool_id: str, category: ToolCategory) -> MagicMock:
    md = ToolMetadata(id=tool_id, display_name=tool_id, category=category, description="")
    return MagicMock(metadata=md)


_REG = {
    "emagine_vector_search": _make_md("emagine_vector_search", ToolCategory.RETRIEVAL),
    "emagine_sql_search": _make_md("emagine_sql_search", ToolCategory.RETRIEVAL),
    "perplexity_search": _make_md("perplexity_search", ToolCategory.WEB_SEARCH),
}


@pytest.fixture
def captured_attrs():
    return {}


@pytest.fixture
def mock_env(monkeypatch, captured_attrs):
    """Mock the LLM / registry / config boundary for finalize + tool_node."""
    from retrieval_agent.core.config import JudgeConfig

    fake_reg = MagicMock()
    fake_reg.get = lambda tid: _REG.get(tid)
    fake_reg.list_ids = lambda: list(_REG.keys())

    graph_cfg = MagicMock(
        max_tool_iterations=5,
        turn_intent=MagicMock(
            flag_state="guided",
            vocabulary_token_cap=80,
            short_circuit_confidence_floor=0.7,
        ),
    )

    monkeypatch.setattr("retrieval_agent.graph.nodes.finalize.get_graph_config", lambda: graph_cfg)
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.get_generation_config",
        lambda: MagicMock(
            model="vertex_ai/gemini-2.5-flash",
            agent_model="",
            direct_response_model="",
            temperature=0.0,
        ),
    )
    monkeypatch.setattr("retrieval_agent.graph.nodes.finalize.get_tool_registry", lambda: fake_reg)
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.get_judge_config",
        lambda: JudgeConfig(enabled=False),
    )
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.add_node_attributes",
        lambda _node, **kw: captured_attrs.update(kw),
    )
    # tool_node imports
    monkeypatch.setattr("retrieval_agent.graph.nodes.tool_node.get_tool_registry", lambda: fake_reg)
    monkeypatch.setattr("retrieval_agent.core.config.get_graph_config", lambda: graph_cfg)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_lane_attributes_emitted_under_guided_mode(mock_env, captured_attrs):
    """Guided mode: full attribute catalogue lands on the finalize span."""
    from retrieval_agent.graph.nodes.finalize import finalize_node

    turn_intent = {
        "lane": "HYBRID",
        "lane_confidence": 0.87,
        "reasoning": "internal entity + news signal",
        "internal_entity_evidence": ["emagine"],
        "external_signal_evidence": ["news"],
        "evidence_mismatch": False,
        "confidence_below_floor": False,
    }

    state = {
        "messages": [
            HumanMessage(content="Any news about emagine?"),
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "1", "name": "emagine_vector_search", "args": {}},
                    {"id": "2", "name": "perplexity_search", "args": {}},
                ],
            ),
            ToolMessage(content="internal result", tool_call_id="1", name="emagine_vector_search"),
            ToolMessage(content="web result", tool_call_id="2", name="perplexity_search"),
            AIMessage(content="Both internal KB and web sources agree ..."),
        ],
        "tool_rounds": 1,
        "errors": [],
        "tools": [
            {"name": "emagine_vector_search"},
            {"name": "perplexity_search"},
        ],
        "_graph_start_time": 0.0,
        "_tool_latency_ms": 0,
        "tool_output_metas": [
            {"tool_id": "emagine_vector_search"},
            {"tool_id": "perplexity_search"},
        ],
        "user_context": {},
        "ag_ui": {},
        "documents": [],
        "query": "Any news about emagine?",
        "turn_intent": turn_intent,
        "execution_meta": {
            "lane_verifier_action": "pass",
            "hybrid_recovery_failed": False,
        },
    }

    await finalize_node(state, MagicMock(get=lambda *a, **kw: {}))

    # Full attribute catalogue from contracts/observability-attributes.md
    required_attrs = [
        "turn.flag_state",
        "turn.lane_predicted",
        "turn.lane_observed",
        "turn.lane_verifier_action",
        "turn.classifier_confidence",
        "turn.internal_entity_evidence",
        "turn.external_signal_evidence",
        "turn.classifier_evidence_mismatch",
        "turn.classifier_confidence_below_floor",
        "turn.hybrid_recovery_failed",
    ]
    missing = [k for k in required_attrs if k not in captured_attrs]
    assert not missing, f"missing lane attrs: {missing}"

    assert captured_attrs["turn.flag_state"] == "guided"
    assert captured_attrs["turn.lane_predicted"] == "HYBRID"
    assert captured_attrs["turn.lane_observed"] == "HYBRID"  # both paradigms fired
    assert captured_attrs["turn.classifier_confidence"] == 0.87
    assert "emagine" in captured_attrs["turn.internal_entity_evidence"]
    assert "news" in captured_attrs["turn.external_signal_evidence"]
    assert captured_attrs["turn.lane_verifier_action"] == "pass"
    assert captured_attrs["turn.hybrid_recovery_failed"] is False
