"""Spec 020 T027-T028 — ``<turn_intent>`` block injection in agent prompt.

The block must:
  - Appear at the start of the dynamic suffix (prepended to tool_guide),
    NOT inside the cached static prefix which ends at
    ``_STATIC_SUFFIX_MARKER``.
  - Be absent when flag_state is ``disabled`` or ``shadow``.
  - Be present when flag_state is ``guided`` or ``enforced`` AND
    ``state.turn_intent`` carries a non-UNDETERMINED lane.
  - Contain the lane, confidence, evidence lists, an action line, an
    override-permission line, and the trust-boundary instruction.
  - Produce empty output when lane is UNDETERMINED or turn_intent is None.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from retrieval_agent.graph.nodes.agent import _STATIC_SUFFIX_MARKER, _build_turn_intent_block
from retrieval_agent.graph.state import create_initial_state


def _make_state_with_intent(lane: str, **extras) -> dict:
    state = create_initial_state("test query")
    state["turn_intent"] = {
        "lane": lane,
        "lane_confidence": extras.get("lane_confidence", 0.9),
        "reasoning": extras.get("reasoning", ""),
        "internal_entity_evidence": extras.get("internal_entity_evidence", []),
        "external_signal_evidence": extras.get("external_signal_evidence", []),
        "confidence_below_floor": extras.get("confidence_below_floor", False),
    }
    return state


def _patch_flag(flag_state: str):
    """Patch at the source — agent.py imports get_graph_config locally."""
    return patch(
        "retrieval_agent.core.config.get_graph_config",
        return_value=MagicMock(turn_intent=MagicMock(flag_state=flag_state)),
    )


class TestBlockGating:
    """Flag-state controls whether the block is injected at all."""

    def test_disabled_returns_empty(self):
        state = _make_state_with_intent("HYBRID")
        with _patch_flag("disabled"):
            assert _build_turn_intent_block(state) == ""

    def test_shadow_returns_empty(self):
        state = _make_state_with_intent("HYBRID")
        with _patch_flag("shadow"):
            assert _build_turn_intent_block(state) == ""

    def test_guided_injects_block(self):
        state = _make_state_with_intent("HYBRID")
        with _patch_flag("guided"):
            block = _build_turn_intent_block(state)
        assert block
        assert "<turn_intent>" in block
        assert "</turn_intent>" in block

    def test_enforced_injects_block(self):
        state = _make_state_with_intent("HYBRID")
        with _patch_flag("enforced"):
            block = _build_turn_intent_block(state)
        assert block
        assert "Declared lane: HYBRID" in block


class TestBlockContent:
    """Block contains the contract-required fields."""

    def test_hybrid_action_line_mentions_both_paradigms(self):
        state = _make_state_with_intent(
            "HYBRID",
            lane_confidence=0.87,
            reasoning="internal entity + market signal",
            internal_entity_evidence=["emagine"],
            external_signal_evidence=["market"],
        )
        with _patch_flag("enforced"):
            block = _build_turn_intent_block(state)
        assert "HYBRID" in block
        assert "0.87" in block
        lower = block.lower()
        assert "internal kb" in lower or "internal_kb" in lower
        assert "web tool" in lower
        assert "emagine" in block
        assert "market" in block

    def test_llm_only_action_line(self):
        state = _make_state_with_intent("LLM_ONLY", lane_confidence=0.95)
        with _patch_flag("enforced"):
            block = _build_turn_intent_block(state)
        assert "LLM_ONLY" in block
        assert "no tool calls" in block.lower() or "answer directly" in block.lower()

    def test_internal_action_line(self):
        state = _make_state_with_intent("INTERNAL", lane_confidence=0.9)
        with _patch_flag("enforced"):
            block = _build_turn_intent_block(state)
        assert "INTERNAL" in block
        assert "Web search is NOT expected" in block

    def test_external_action_line(self):
        state = _make_state_with_intent("EXTERNAL", lane_confidence=0.9)
        with _patch_flag("enforced"):
            block = _build_turn_intent_block(state)
        assert "EXTERNAL" in block
        assert "web tools only" in block.lower()

    def test_low_confidence_softens_action(self):
        state = _make_state_with_intent("HYBRID", confidence_below_floor=True)
        with _patch_flag("enforced"):
            block = _build_turn_intent_block(state)
        assert "Consider:" in block

    def test_block_always_includes_override_permission(self):
        state = _make_state_with_intent("HYBRID")
        with _patch_flag("enforced"):
            block = _build_turn_intent_block(state)
        assert "override" in block.lower() or "Override" in block

    def test_block_always_includes_trust_boundary_instruction(self):
        state = _make_state_with_intent("HYBRID")
        with _patch_flag("enforced"):
            block = _build_turn_intent_block(state)
        assert "Do NOT reference" in block or "Do not reference" in block
        assert "final user-facing answer" in block


class TestUndeterminedAndNone:
    """UNDETERMINED and None turn_intent both short-circuit to empty."""

    def test_undetermined_returns_empty(self):
        state = _make_state_with_intent("UNDETERMINED")
        with _patch_flag("enforced"):
            assert _build_turn_intent_block(state) == ""

    def test_none_turn_intent_returns_empty(self):
        state = create_initial_state("test")
        # turn_intent is None by default from create_initial_state
        with _patch_flag("enforced"):
            assert _build_turn_intent_block(state) == ""


class TestStaticPrefixBoundary:
    """T027 — block must sit AFTER _STATIC_SUFFIX_MARKER in the rendered prompt."""

    def test_block_not_inside_static_prefix(self):
        from retrieval_agent.graph.nodes.agent import _build_system_prompt

        state = _make_state_with_intent("HYBRID")
        with _patch_flag("enforced"):
            prompt = _build_system_prompt(state, tools=None, registry=None, user_memory="")

        # The static-suffix marker is the last token of the cached prefix.
        marker_idx = prompt.find(_STATIC_SUFFIX_MARKER)
        assert marker_idx >= 0, "prompt must contain the static-suffix marker"

        # The turn_intent block must appear after that marker.
        block_idx = prompt.find("<turn_intent>")
        assert block_idx >= 0, "turn_intent block should appear in the rendered prompt"
        assert block_idx > marker_idx, (
            "turn_intent block leaked into the cached static prefix — "
            "this would bust the prompt cache on every turn."
        )

    def test_disabled_no_block_in_rendered_prompt(self):
        from retrieval_agent.graph.nodes.agent import _build_system_prompt

        state = _make_state_with_intent("HYBRID")
        with _patch_flag("disabled"):
            prompt = _build_system_prompt(state, tools=None, registry=None, user_memory="")
        assert "<turn_intent>" not in prompt
