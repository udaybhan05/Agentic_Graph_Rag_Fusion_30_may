"""Spec 020 — tool_node lane-alignment verifier tests.

Phase 2 ships only rules 1 and 9 (pass-through). The remaining rows of
the decision matrix from
``specs/020-tool-lane-selection/contracts/verifier-behaviour.md`` land
in Phase 3 (T018 onwards). Tests added here assert the pass-through
behaviour and the paradigm-set wiring so later phases can extend
without reshaping the call surface.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from retrieval_agent.graph.nodes.tool_node import (
    _LANE_TO_REQUIRED_PARADIGMS,
    VerifierDecision,
    _derive_available_paradigms,
    _derive_pending_paradigms,
    _verify_lane_alignment,
)
from retrieval_agent.tools.registry.models import ToolCategory, ToolMetadata


def _make_reg(tool_id: str, category: ToolCategory) -> MagicMock:
    meta = ToolMetadata(
        id=tool_id,
        display_name=tool_id,
        category=category,
        description="test",
    )
    return MagicMock(metadata=meta)


@pytest.fixture
def mock_registry():
    """Patch the registry with a small fixture covering every paradigm."""
    fake = MagicMock()
    mapping = {
        "emagine_vector_search": _make_reg("emagine_vector_search", ToolCategory.RETRIEVAL),
        "emagine_sql_search": _make_reg("emagine_sql_search", ToolCategory.RETRIEVAL),
        "personal_rag": _make_reg("personal_rag", ToolCategory.PERSONAL),
        "perplexity_search": _make_reg("perplexity_search", ToolCategory.WEB_SEARCH),
        "tavily_search": _make_reg("tavily_search", ToolCategory.WEB_SEARCH),
        "date_time": _make_reg("date_time", ToolCategory.UTILITY),
        "mermaid_chart": _make_reg("mermaid_chart", ToolCategory.UTILITY),
    }
    fake.get = lambda tid: mapping.get(tid)
    with patch("retrieval_agent.graph.nodes.tool_node.get_tool_registry", return_value=fake):
        yield fake


class TestParadigmDerivation:
    """Helpers that underpin the verifier's decision matrix."""

    def test_pending_utility_tools_excluded(self, mock_registry):
        result = _derive_pending_paradigms(
            [
                {"name": "emagine_vector_search"},
                {"name": "date_time"},
                {"name": "mermaid_chart"},
            ]
        )
        assert result == frozenset({"INTERNAL_KB"})

    def test_pending_mixed_paradigms(self, mock_registry):
        result = _derive_pending_paradigms(
            [
                {"name": "emagine_vector_search"},
                {"name": "perplexity_search"},
            ]
        )
        assert result == frozenset({"INTERNAL_KB", "WEB"})

    def test_pending_empty_list_returns_empty(self, mock_registry):
        assert _derive_pending_paradigms([]) == frozenset()

    def test_pending_unknown_tool_skipped(self, mock_registry):
        result = _derive_pending_paradigms(
            [{"name": "unknown_tool"}, {"name": "emagine_sql_search"}]
        )
        assert result == frozenset({"INTERNAL_KB"})

    def test_available_derived_from_bound_tools(self, mock_registry):
        result = _derive_available_paradigms(
            [
                {"name": "emagine_vector_search"},
                {"name": "perplexity_search"},
                {"name": "date_time"},  # UTILITY excluded
            ]
        )
        assert result == frozenset({"INTERNAL_KB", "WEB"})

    def test_available_internal_only_tenant(self, mock_registry):
        result = _derive_available_paradigms(
            [{"name": "emagine_vector_search"}, {"name": "date_time"}]
        )
        assert result == frozenset({"INTERNAL_KB"})

    def test_available_empty_returns_empty(self, mock_registry):
        assert _derive_available_paradigms([]) == frozenset()


class TestLaneToRequiredMapping:
    """The public mapping from lane labels to required paradigms."""

    def test_llm_only_requires_nothing(self):
        assert _LANE_TO_REQUIRED_PARADIGMS["LLM_ONLY"] == frozenset()

    def test_internal_requires_internal_kb(self):
        assert _LANE_TO_REQUIRED_PARADIGMS["INTERNAL"] == frozenset({"INTERNAL_KB"})

    def test_external_requires_web(self):
        assert _LANE_TO_REQUIRED_PARADIGMS["EXTERNAL"] == frozenset({"WEB"})

    def test_hybrid_requires_both(self):
        assert _LANE_TO_REQUIRED_PARADIGMS["HYBRID"] == frozenset({"INTERNAL_KB", "WEB"})

    def test_undetermined_requires_nothing(self):
        assert _LANE_TO_REQUIRED_PARADIGMS["UNDETERMINED"] == frozenset()


class TestVerifierRule1NoClassification:
    """Rule 1: turn_intent=None or lane=UNDETERMINED → pass."""

    def test_none_turn_intent_passes(self, mock_registry):
        decision = _verify_lane_alignment(
            pending_calls=[{"name": "emagine_vector_search"}],
            turn_intent=None,
            available_tools=[],
        )
        assert decision.action == "pass"
        assert decision.reason == "no_classification"

    def test_undetermined_passes(self, mock_registry):
        decision = _verify_lane_alignment(
            pending_calls=[{"name": "perplexity_search"}],
            turn_intent={"lane": "UNDETERMINED"},
            available_tools=[],
        )
        assert decision.action == "pass"
        assert decision.reason == "no_classification"

    def test_missing_lane_key_passes(self, mock_registry):
        """Defensive: a malformed turn_intent without ``lane`` defaults UNDETERMINED."""
        decision = _verify_lane_alignment(
            pending_calls=[],
            turn_intent={},  # no lane key
            available_tools=[],
        )
        assert decision.action == "pass"


_HYBRID_TOOLS = [
    {"name": "emagine_vector_search"},
    {"name": "perplexity_search"},
]


class TestVerifierRule2LowConfidenceHybrid:
    """Rule 2: HYBRID mismatch at low confidence → advisory, not short_circuit."""

    def test_low_confidence_hybrid_mismatch_advisory(self, mock_registry):
        decision = _verify_lane_alignment(
            pending_calls=[{"name": "emagine_vector_search"}],  # INTERNAL_KB only
            turn_intent={"lane": "HYBRID", "lane_confidence": 0.5},  # below 0.7 floor
            available_tools=_HYBRID_TOOLS,
        )
        assert decision.action == "advisory"
        assert decision.reason == "advisory_low_confidence_hybrid"

    def test_confidence_at_floor_still_short_circuits(self, mock_registry):
        """lane_confidence exactly at floor satisfies the >= check — enforce."""
        decision = _verify_lane_alignment(
            pending_calls=[{"name": "emagine_vector_search"}],
            turn_intent={"lane": "HYBRID", "lane_confidence": 0.7},
            available_tools=_HYBRID_TOOLS,
        )
        assert decision.action == "short_circuit"


class TestVerifierRule3AutoDowngrade:
    """Rule 3: required paradigm not bound → advisory_downgraded."""

    def test_hybrid_without_web_tools_downgrades(self, mock_registry):
        decision = _verify_lane_alignment(
            pending_calls=[{"name": "emagine_vector_search"}],
            turn_intent={"lane": "HYBRID", "lane_confidence": 0.9},
            available_tools=[{"name": "emagine_vector_search"}],  # no WEB
        )
        assert decision.action == "advisory_downgraded"
        assert "web" in decision.reason

    def test_external_without_web_tools_downgrades(self, mock_registry):
        decision = _verify_lane_alignment(
            pending_calls=[{"name": "emagine_vector_search"}],
            turn_intent={"lane": "EXTERNAL", "lane_confidence": 0.9},
            available_tools=[{"name": "emagine_vector_search"}],
        )
        assert decision.action == "advisory_downgraded"

    def test_llm_only_never_downgrades(self, mock_registry):
        """LLM_ONLY has empty required set → rule 3 doesn't fire."""
        decision = _verify_lane_alignment(
            pending_calls=[],
            turn_intent={"lane": "LLM_ONLY", "lane_confidence": 0.95},
            available_tools=[],
        )
        assert decision.action == "pass"


class TestVerifierRule4DoomLoop:
    """Rule 4: second consecutive HYBRID short-circuit → abandon loop."""

    def test_first_hybrid_mismatch_short_circuits(self, mock_registry):
        decision = _verify_lane_alignment(
            pending_calls=[{"name": "emagine_vector_search"}],
            turn_intent={"lane": "HYBRID", "lane_confidence": 0.9},
            available_tools=_HYBRID_TOOLS,
            short_circuit_count_this_turn=0,
        )
        assert decision.action == "short_circuit"

    def test_second_hybrid_mismatch_abandons(self, mock_registry):
        decision = _verify_lane_alignment(
            pending_calls=[{"name": "emagine_vector_search"}],
            turn_intent={"lane": "HYBRID", "lane_confidence": 0.9},
            available_tools=_HYBRID_TOOLS,
            short_circuit_count_this_turn=1,  # already fired once
        )
        assert decision.action == "pass"
        assert decision.reason == "hybrid_loop_abandoned"


class TestVerifierRule5LlmOnlyViolation:
    """Rule 5: LLM_ONLY with any non-utility pending → advisory."""

    def test_llm_only_with_internal_tool_advisory(self, mock_registry):
        decision = _verify_lane_alignment(
            pending_calls=[{"name": "emagine_vector_search"}],
            turn_intent={"lane": "LLM_ONLY", "lane_confidence": 0.95},
            available_tools=_HYBRID_TOOLS,
        )
        assert decision.action == "advisory"
        assert decision.reason == "advisory_llm_only_violated"

    def test_llm_only_with_web_tool_advisory(self, mock_registry):
        decision = _verify_lane_alignment(
            pending_calls=[{"name": "perplexity_search"}],
            turn_intent={"lane": "LLM_ONLY", "lane_confidence": 0.95},
            available_tools=_HYBRID_TOOLS,
        )
        assert decision.action == "advisory"

    def test_llm_only_with_utility_passes(self, mock_registry):
        """UTILITY tools are excluded from the pending-paradigm set."""
        decision = _verify_lane_alignment(
            pending_calls=[{"name": "date_time"}],
            turn_intent={"lane": "LLM_ONLY", "lane_confidence": 0.95},
            available_tools=[],
        )
        assert decision.action == "pass"


class TestVerifierRule6HybridShortCircuit:
    """Rule 6: HYBRID with only one paradigm → short_circuit."""

    def test_hybrid_internal_only_short_circuits(self, mock_registry):
        decision = _verify_lane_alignment(
            pending_calls=[{"name": "emagine_vector_search"}],
            turn_intent={"lane": "HYBRID", "lane_confidence": 0.9},
            available_tools=_HYBRID_TOOLS,
        )
        assert decision.action == "short_circuit"
        assert "web" in decision.reason

    def test_hybrid_web_only_short_circuits(self, mock_registry):
        decision = _verify_lane_alignment(
            pending_calls=[{"name": "perplexity_search"}],
            turn_intent={"lane": "HYBRID", "lane_confidence": 0.9},
            available_tools=_HYBRID_TOOLS,
        )
        assert decision.action == "short_circuit"
        assert "internal_kb" in decision.reason

    def test_hybrid_both_paradigms_passes(self, mock_registry):
        decision = _verify_lane_alignment(
            pending_calls=[
                {"name": "emagine_vector_search"},
                {"name": "perplexity_search"},
            ],
            turn_intent={"lane": "HYBRID", "lane_confidence": 0.9},
            available_tools=_HYBRID_TOOLS,
        )
        assert decision.action == "pass"


class TestVerifierRule7InternalWebOnly:
    """Rule 7: INTERNAL lane but only WEB pending → advisory."""

    def test_internal_web_only_advisory(self, mock_registry):
        decision = _verify_lane_alignment(
            pending_calls=[{"name": "perplexity_search"}],
            turn_intent={"lane": "INTERNAL", "lane_confidence": 0.9},
            available_tools=_HYBRID_TOOLS,
        )
        assert decision.action == "advisory"
        assert decision.reason == "advisory_internal_web_only"

    def test_internal_mixed_paradigms_passes(self, mock_registry):
        """Mixed INTERNAL_KB + WEB on INTERNAL is fine — user may want both."""
        decision = _verify_lane_alignment(
            pending_calls=[
                {"name": "emagine_vector_search"},
                {"name": "perplexity_search"},
            ],
            turn_intent={"lane": "INTERNAL", "lane_confidence": 0.9},
            available_tools=_HYBRID_TOOLS,
        )
        assert decision.action == "pass"

    def test_internal_correct_passes(self, mock_registry):
        decision = _verify_lane_alignment(
            pending_calls=[{"name": "emagine_sql_search"}],
            turn_intent={"lane": "INTERNAL", "lane_confidence": 0.9},
            available_tools=[{"name": "emagine_sql_search"}],
        )
        assert decision.action == "pass"
        assert decision.pending_paradigms == frozenset({"INTERNAL_KB"})


class TestVerifierRule8ExternalWithInternal:
    """Rule 8: EXTERNAL lane with any INTERNAL_KB pending → advisory."""

    def test_external_with_internal_advisory(self, mock_registry):
        decision = _verify_lane_alignment(
            pending_calls=[{"name": "emagine_vector_search"}],
            turn_intent={"lane": "EXTERNAL", "lane_confidence": 0.9},
            available_tools=_HYBRID_TOOLS,
        )
        assert decision.action == "advisory"
        assert decision.reason == "advisory_external_with_internal"

    def test_external_web_only_passes(self, mock_registry):
        decision = _verify_lane_alignment(
            pending_calls=[{"name": "perplexity_search"}],
            turn_intent={"lane": "EXTERNAL", "lane_confidence": 0.9},
            available_tools=[{"name": "perplexity_search"}],
        )
        assert decision.action == "pass"


class TestCountShortCircuitsThisTurn:
    """T019 — helper that scans messages for prior verifier short-circuits."""

    def test_empty_state_returns_zero(self):
        from retrieval_agent.graph.nodes.tool_node import _count_short_circuits_this_turn

        assert _count_short_circuits_this_turn({"messages": []}) == 0

    def test_no_system_messages_returns_zero(self):
        from langchain_core.messages import AIMessage, HumanMessage

        from retrieval_agent.graph.nodes.tool_node import _count_short_circuits_this_turn

        state = {
            "messages": [
                HumanMessage(content="hi"),
                AIMessage(content="hello"),
            ]
        }
        assert _count_short_circuits_this_turn(state) == 0

    def test_counts_short_circuit_messages(self):
        from langchain_core.messages import HumanMessage, SystemMessage

        from retrieval_agent.graph.nodes.tool_node import (
            _SHORT_CIRCUIT_MARKER,
            _VERIFIER_MSG_NAME,
            _count_short_circuits_this_turn,
        )

        state = {
            "messages": [
                HumanMessage(content="any news about emagine?"),
                SystemMessage(
                    content=f"{_SHORT_CIRCUIT_MARKER}\n\nDeclared lane: HYBRID",
                    name=_VERIFIER_MSG_NAME,
                ),
            ]
        }
        assert _count_short_circuits_this_turn(state) == 1

    def test_human_message_resets_count(self):
        """Prior-turn short-circuits don't count against the current turn."""
        from langchain_core.messages import HumanMessage, SystemMessage

        from retrieval_agent.graph.nodes.tool_node import (
            _SHORT_CIRCUIT_MARKER,
            _VERIFIER_MSG_NAME,
            _count_short_circuits_this_turn,
        )

        state = {
            "messages": [
                HumanMessage(content="first turn"),
                SystemMessage(
                    content=f"{_SHORT_CIRCUIT_MARKER}\n\n...",
                    name=_VERIFIER_MSG_NAME,
                ),
                HumanMessage(content="second turn"),  # resets counter
                SystemMessage(
                    content=f"{_SHORT_CIRCUIT_MARKER}\n\n...",
                    name=_VERIFIER_MSG_NAME,
                ),
            ]
        }
        # Only one short-circuit since the latest HumanMessage.
        assert _count_short_circuits_this_turn(state) == 1

    def test_ignores_other_system_message_names(self):
        from langchain_core.messages import HumanMessage, SystemMessage

        from retrieval_agent.graph.nodes.tool_node import _count_short_circuits_this_turn

        state = {
            "messages": [
                HumanMessage(content="q"),
                SystemMessage(content="[TOOL_RECOVERY_HINT]", name="system_tool_recovery"),
                SystemMessage(content="[VERIFIER — advisory]", name="system_verifier"),
            ]
        }
        # advisory has a different marker than short_circuit; count=0.
        assert _count_short_circuits_this_turn(state) == 0


class TestBuildVerifierMessage:
    """T020 — SystemMessage template shapes."""

    def _decision(self, action: str, reason: str, **extras) -> VerifierDecision:
        return VerifierDecision(action=action, reason=reason, **extras)

    def test_short_circuit_message_contains_required_fields(self):
        from retrieval_agent.graph.nodes.tool_node import (
            _SHORT_CIRCUIT_MARKER,
            _build_verifier_message,
        )

        decision = self._decision(
            "short_circuit",
            "short_circuit_hybrid_missing_web",
            pending_paradigms=frozenset({"INTERNAL_KB"}),
            required_paradigms=frozenset({"INTERNAL_KB", "WEB"}),
        )
        ti = {
            "lane": "HYBRID",
            "lane_confidence": 0.87,
            "internal_entity_evidence": ["emagine"],
            "external_signal_evidence": ["market"],
        }
        msg = _build_verifier_message(decision, ti)
        content = msg.content
        assert isinstance(content, str)
        assert _SHORT_CIRCUIT_MARKER in content
        assert "HYBRID" in content
        assert "0.87" in content
        assert "WEB" in content
        assert "emagine" in content
        assert "market" in content
        assert msg.name == "system_verifier"

    def test_advisory_downgraded_message_labels_gap(self):
        from retrieval_agent.graph.nodes.tool_node import (
            _DOWNGRADED_MARKER,
            _build_verifier_message,
        )

        decision = self._decision(
            "advisory_downgraded",
            "downgraded_paradigm_not_bound_web",
            pending_paradigms=frozenset({"INTERNAL_KB"}),
            required_paradigms=frozenset({"INTERNAL_KB", "WEB"}),
            available_paradigms=frozenset({"INTERNAL_KB"}),
        )
        msg = _build_verifier_message(decision, {"lane": "HYBRID", "lane_confidence": 0.9})
        assert _DOWNGRADED_MARKER in msg.content
        assert "WEB" in msg.content

    def test_advisory_llm_only_message_includes_reason(self):
        from retrieval_agent.graph.nodes.tool_node import (
            _ADVISORY_MARKER,
            _build_verifier_message,
        )

        decision = self._decision(
            "advisory",
            "advisory_llm_only_violated",
            pending_paradigms=frozenset({"INTERNAL_KB"}),
        )
        msg = _build_verifier_message(decision, {"lane": "LLM_ONLY", "lane_confidence": 0.95})
        assert _ADVISORY_MARKER in msg.content
        assert "LLM_ONLY" in msg.content
        assert "INTERNAL_KB" in msg.content

    def test_none_turn_intent_survives(self):
        """Helper should not crash when turn_intent is None (defensive)."""
        from retrieval_agent.graph.nodes.tool_node import _build_verifier_message

        decision = self._decision("advisory", "advisory_llm_only_violated")
        msg = _build_verifier_message(decision, None)
        assert "UNDETERMINED" in msg.content or "advisory" in msg.content.lower()


class TestExternalWithoutWebTenant:
    """T040 — EXTERNAL on a tenant without WEB tools bound.

    The rule-3 auto-downgrade must fire ahead of any INTERNAL-advisory,
    AND the emitted message must label the gap honestly so the agent
    can flag it in the user-facing answer.
    """

    def test_external_with_only_internal_tools_auto_downgrades(self, mock_registry):
        decision = _verify_lane_alignment(
            pending_calls=[{"name": "emagine_vector_search"}],
            turn_intent={"lane": "EXTERNAL", "lane_confidence": 0.9},
            available_tools=[{"name": "emagine_vector_search"}],
        )
        assert decision.action == "advisory_downgraded"
        assert "web" in decision.reason

    def test_downgrade_message_labels_gap(self):
        """Emitted SystemMessage names WEB as the missing paradigm."""
        from retrieval_agent.graph.nodes.tool_node import (
            _DOWNGRADED_MARKER,
            _build_verifier_message,
        )

        decision = VerifierDecision(
            action="advisory_downgraded",
            reason="downgraded_paradigm_not_bound_web",
            pending_paradigms=frozenset({"INTERNAL_KB"}),
            required_paradigms=frozenset({"WEB"}),
            available_paradigms=frozenset({"INTERNAL_KB"}),
        )
        ti = {"lane": "EXTERNAL", "lane_confidence": 0.9}
        msg = _build_verifier_message(decision, ti)
        content = msg.content
        assert _DOWNGRADED_MARKER in content
        assert "EXTERNAL" in content
        assert "WEB" in content
        assert "not bound" in content
        assert "label the gap" in content or "fabricat" in content

    def test_hybrid_on_internal_only_tenant_auto_downgrades(self, mock_registry):
        """Companion — HYBRID on same internal-only tenant should also downgrade."""
        decision = _verify_lane_alignment(
            pending_calls=[{"name": "emagine_vector_search"}],
            turn_intent={"lane": "HYBRID", "lane_confidence": 0.9},
            available_tools=[{"name": "emagine_vector_search"}],
        )
        assert decision.action == "advisory_downgraded"


class TestVerifierDecisionDataclass:
    """Contract stability for the VerifierDecision shape consumed by callers."""

    def test_default_frozensets(self):
        d = VerifierDecision(action="pass", reason="match")
        assert d.pending_paradigms == frozenset()
        assert d.required_paradigms == frozenset()
        assert d.available_paradigms == frozenset()

    def test_decision_is_frozen(self):
        d = VerifierDecision(action="pass", reason="match")
        with pytest.raises(AttributeError):
            d.action = "short_circuit"  # type: ignore[misc]
