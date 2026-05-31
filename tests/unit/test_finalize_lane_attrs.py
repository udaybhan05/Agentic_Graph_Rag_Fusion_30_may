"""Spec 020 T041-T044 — lane observability attributes emitted by finalize.

Asserts the full attribute catalogue from
``specs/020-tool-lane-selection/contracts/observability-attributes.md``
across flag-state × turn_intent × observed-paradigm combinations.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from retrieval_agent.tools.registry.models import ToolCategory, ToolMetadata


def _make_state(**overrides) -> dict:
    base = {
        "messages": [],
        "tool_rounds": 0,
        "errors": [],
        "tools": [],
        "_graph_start_time": 0.0,
        "_tool_latency_ms": 0,
        "tool_output_metas": [],
        "user_context": {},
        "ag_ui": {},
        "documents": [],
        "query": "",
        "turn_intent": None,
    }
    base.update(overrides)
    return base


def _reg_entry(tool_id: str, category: ToolCategory) -> MagicMock:
    md = ToolMetadata(id=tool_id, display_name=tool_id, category=category, description="")
    return MagicMock(metadata=md)


_REG = {
    "emagine_vector_search": _reg_entry("emagine_vector_search", ToolCategory.RETRIEVAL),
    "emagine_sql_search": _reg_entry("emagine_sql_search", ToolCategory.RETRIEVAL),
    "perplexity_search": _reg_entry("perplexity_search", ToolCategory.WEB_SEARCH),
    "date_time": _reg_entry("date_time", ToolCategory.UTILITY),
}


def _mock_env(
    monkeypatch,
    *,
    flag_state: str,
    vocabulary_token_cap: int = 80,
    short_circuit_confidence_floor: float = 0.7,
) -> None:
    """Patch finalize's config + registry + judge to the minimum viable stubs."""
    from retrieval_agent.core.config import JudgeConfig

    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.get_graph_config",
        lambda: MagicMock(
            max_tool_iterations=5,
            turn_intent=MagicMock(
                flag_state=flag_state,
                vocabulary_token_cap=vocabulary_token_cap,
                short_circuit_confidence_floor=short_circuit_confidence_floor,
            ),
        ),
    )
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.get_generation_config",
        lambda: MagicMock(
            model="vertex_ai/gemini-2.5-flash",
            agent_model="",
            direct_response_model="",
            temperature=0.0,
        ),
    )
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.get_tool_registry",
        lambda: MagicMock(get=lambda tid: _REG.get(tid), list_ids=lambda: list(_REG.keys())),
    )
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.get_judge_config",
        lambda: JudgeConfig(enabled=False),
    )


@pytest.mark.asyncio
class TestLaneAttributesDisabled:
    async def test_disabled_emits_no_lane_attrs(self, monkeypatch):
        captured: dict = {}
        _mock_env(monkeypatch, flag_state="disabled")
        monkeypatch.setattr(
            "retrieval_agent.graph.nodes.finalize.add_node_attributes",
            lambda _node, **kw: captured.update(kw),
        )

        from retrieval_agent.graph.nodes.finalize import finalize_node

        state = _make_state(
            messages=[HumanMessage(content="hi"), AIMessage(content="hello")],
            turn_intent={
                "lane": "HYBRID",
                "lane_confidence": 0.9,
            },
        )
        await finalize_node(state, MagicMock(get=lambda *a, **kw: {}))

        # No turn.* attrs when flag is disabled
        turn_attrs = {k for k in captured if k.startswith("turn.")}
        assert turn_attrs == set(), f"unexpected turn.* attrs under disabled flag: {turn_attrs}"


@pytest.mark.asyncio
class TestLaneAttributesShadow:
    """Shadow mode: emits all observability attrs but no block injection."""

    async def test_hybrid_classification_emits_full_catalogue(self, monkeypatch):
        captured: dict = {}
        _mock_env(monkeypatch, flag_state="shadow")
        monkeypatch.setattr(
            "retrieval_agent.graph.nodes.finalize.add_node_attributes",
            lambda _node, **kw: captured.update(kw),
        )

        from retrieval_agent.graph.nodes.finalize import finalize_node

        state = _make_state(
            messages=[
                HumanMessage(content="Any news about emagine?"),
                AIMessage(
                    content="",
                    tool_calls=[{"id": "1", "name": "emagine_vector_search", "args": {}}],
                ),
                ToolMessage(content="result", tool_call_id="1", name="emagine_vector_search"),
                AIMessage(content="Final answer."),
            ],
            tool_output_metas=[{"tool_id": "emagine_vector_search"}],
            turn_intent={
                "lane": "HYBRID",
                "lane_confidence": 0.9,
                "internal_entity_evidence": ["emagine"],
                "external_signal_evidence": ["news"],
                "evidence_mismatch": False,
                "confidence_below_floor": False,
            },
            execution_meta={
                "lane_verifier_action": "would_short_circuit_hybrid_missing_web",
                "hybrid_recovery_failed": False,
            },
        )
        await finalize_node(state, MagicMock(get=lambda *a, **kw: {}))

        assert captured["turn.flag_state"] == "shadow"
        assert captured["turn.lane_predicted"] == "HYBRID"
        assert captured["turn.lane_observed"] == "INTERNAL"  # only internal fired
        assert captured["turn.classifier_confidence"] == 0.9
        assert "emagine" in captured["turn.internal_entity_evidence"]
        assert "news" in captured["turn.external_signal_evidence"]
        assert captured["turn.classifier_evidence_mismatch"] is False
        assert captured["turn.classifier_confidence_below_floor"] is False
        assert captured["turn.hybrid_recovery_failed"] is False
        assert "would_short_circuit" in captured["turn.lane_verifier_action"]
        # Clean classifier path — no error_type attribute emitted
        assert "turn.classifier_error_type" not in captured


@pytest.mark.asyncio
class TestLaneClassifierErrorType:
    """Spec 020 post-day-1 — surface classifier exception class on finalize span."""

    async def test_error_type_emitted_when_classifier_failed(self, monkeypatch):
        """When the gate's exception handler fires, finalize echoes the
        ``error_type`` the gate stashed into the synthetic turn_intent.
        """
        captured: dict = {}
        _mock_env(monkeypatch, flag_state="shadow")
        monkeypatch.setattr(
            "retrieval_agent.graph.nodes.finalize.add_node_attributes",
            lambda _node, **kw: captured.update(kw),
        )

        from retrieval_agent.graph.nodes.finalize import finalize_node

        state = _make_state(
            messages=[HumanMessage(content="hi"), AIMessage(content="hello")],
            turn_intent={
                "lane": "UNDETERMINED",
                "lane_confidence": 0.0,
                "reasoning": "classifier error: RuntimeError",
                "internal_entity_evidence": [],
                "external_signal_evidence": [],
                "evidence_mismatch": False,
                "confidence_below_floor": True,
                "error_type": "RuntimeError",
            },
        )
        await finalize_node(state, MagicMock(get=lambda *a, **kw: {}))

        assert captured["turn.classifier_error_type"] == "RuntimeError"
        assert captured["turn.lane_predicted"] == "UNDETERMINED"

    async def test_error_type_absent_on_clean_path(self, monkeypatch):
        """Clean classifier runs leave ``turn.classifier_error_type`` unset."""
        captured: dict = {}
        _mock_env(monkeypatch, flag_state="shadow")
        monkeypatch.setattr(
            "retrieval_agent.graph.nodes.finalize.add_node_attributes",
            lambda _node, **kw: captured.update(kw),
        )

        from retrieval_agent.graph.nodes.finalize import finalize_node

        state = _make_state(
            messages=[HumanMessage(content="hi"), AIMessage(content="hello")],
            turn_intent={
                "lane": "INTERNAL",
                "lane_confidence": 0.9,
                "internal_entity_evidence": ["rates"],
                "external_signal_evidence": [],
            },
        )
        await finalize_node(state, MagicMock(get=lambda *a, **kw: {}))

        assert "turn.classifier_error_type" not in captured


@pytest.mark.asyncio
class TestLaneObservedDerivation:
    """Spec 020 T042 — ``turn.lane_observed`` derived from called paradigms."""

    async def test_no_tools_observed_llm_only(self, monkeypatch):
        captured: dict = {}
        _mock_env(monkeypatch, flag_state="enforced")
        monkeypatch.setattr(
            "retrieval_agent.graph.nodes.finalize.add_node_attributes",
            lambda _node, **kw: captured.update(kw),
        )
        from retrieval_agent.graph.nodes.finalize import finalize_node

        state = _make_state(
            messages=[HumanMessage(content="rephrase that"), AIMessage(content="ok")],
            turn_intent={"lane": "LLM_ONLY", "lane_confidence": 0.95},
        )
        await finalize_node(state, MagicMock(get=lambda *a, **kw: {}))
        assert captured["turn.lane_observed"] == "LLM_ONLY"

    async def test_internal_only_observed(self, monkeypatch):
        captured: dict = {}
        _mock_env(monkeypatch, flag_state="enforced")
        monkeypatch.setattr(
            "retrieval_agent.graph.nodes.finalize.add_node_attributes",
            lambda _node, **kw: captured.update(kw),
        )
        from retrieval_agent.graph.nodes.finalize import finalize_node

        state = _make_state(
            messages=[
                HumanMessage(content="rates?"),
                AIMessage(
                    content="",
                    tool_calls=[{"name": "emagine_sql_search", "args": {}, "id": "c1"}],
                ),
                AIMessage(content="ok"),
            ],
            tool_output_metas=[{"tool_id": "emagine_sql_search"}],
            turn_intent={"lane": "INTERNAL", "lane_confidence": 0.9},
        )
        await finalize_node(state, MagicMock(get=lambda *a, **kw: {}))
        assert captured["turn.lane_observed"] == "INTERNAL"

    async def test_hybrid_both_paradigms_observed(self, monkeypatch):
        captured: dict = {}
        _mock_env(monkeypatch, flag_state="enforced")
        monkeypatch.setattr(
            "retrieval_agent.graph.nodes.finalize.add_node_attributes",
            lambda _node, **kw: captured.update(kw),
        )
        from retrieval_agent.graph.nodes.finalize import finalize_node

        state = _make_state(
            messages=[
                HumanMessage(content="emagine news?"),
                AIMessage(
                    content="",
                    tool_calls=[
                        {"name": "emagine_vector_search", "args": {}, "id": "c1"},
                        {"name": "perplexity_search", "args": {}, "id": "c2"},
                    ],
                ),
                AIMessage(content="ok"),
            ],
            tool_output_metas=[
                {"tool_id": "emagine_vector_search"},
                {"tool_id": "perplexity_search"},
            ],
            turn_intent={"lane": "HYBRID", "lane_confidence": 0.9},
        )
        await finalize_node(state, MagicMock(get=lambda *a, **kw: {}))
        assert captured["turn.lane_observed"] == "HYBRID"

    async def test_utility_excluded_from_observation(self, monkeypatch):
        captured: dict = {}
        _mock_env(monkeypatch, flag_state="enforced")
        monkeypatch.setattr(
            "retrieval_agent.graph.nodes.finalize.add_node_attributes",
            lambda _node, **kw: captured.update(kw),
        )
        from retrieval_agent.graph.nodes.finalize import finalize_node

        state = _make_state(
            messages=[
                HumanMessage(content="emagine?"),
                AIMessage(
                    content="",
                    tool_calls=[
                        {"name": "emagine_vector_search", "args": {}, "id": "c1"},
                        {"name": "date_time", "args": {}, "id": "c2"},
                    ],
                ),
                AIMessage(content="ok"),
            ],
            tool_output_metas=[
                {"tool_id": "emagine_vector_search"},
                {"tool_id": "date_time"},  # UTILITY — must not shift lane
            ],
            turn_intent={"lane": "INTERNAL", "lane_confidence": 0.9},
        )
        await finalize_node(state, MagicMock(get=lambda *a, **kw: {}))
        assert captured["turn.lane_observed"] == "INTERNAL"


@pytest.mark.asyncio
class TestExecutionMetaMirrors:
    """Spec 020 — ExecutionMeta carries lane_predicted / observed / confidence."""

    async def test_execution_meta_mirrors_lane(self, monkeypatch):
        _mock_env(monkeypatch, flag_state="enforced")
        monkeypatch.setattr(
            "retrieval_agent.graph.nodes.finalize.add_node_attributes",
            lambda *a, **kw: None,
        )
        from retrieval_agent.graph.nodes.finalize import finalize_node

        state = _make_state(
            messages=[
                HumanMessage(content="hi"),
                AIMessage(
                    content="",
                    tool_calls=[{"name": "emagine_vector_search", "args": {}, "id": "c1"}],
                ),
                AIMessage(content="hello"),
            ],
            tool_output_metas=[{"tool_id": "emagine_vector_search"}],
            turn_intent={
                "lane": "INTERNAL",
                "lane_confidence": 0.88,
            },
        )
        result = await finalize_node(state, MagicMock(get=lambda *a, **kw: {}))
        exec_meta = result["execution_meta"]
        assert exec_meta["lane_predicted"] == "INTERNAL"
        assert exec_meta["lane_observed"] == "INTERNAL"
        assert exec_meta["classifier_confidence"] == 0.88
