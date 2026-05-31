"""``<slash_dispatch>`` block injection in agent prompt.

The block:
  - Appears in the dynamic suffix when ``slash_dispatch_node`` matched
    a Thinky Actions skill on the current turn (``state.slash_dispatch_hint``
    is populated).
  - Stays empty on non-slash turns / unknown slashes / follow-ups within
    the same conversation.
  - Names the target skill and explicitly tells the agent to call it
    after gathering any helpful context — preserving the
    research-then-dispatch contract from PR 22122 without rewriting
    the user's HumanMessage.
  - Carries a trust-boundary instruction so the agent never references
    the slash command in its user-facing answer.
"""

from __future__ import annotations

from retrieval_agent.graph.nodes.agent import _build_slash_dispatch_block
from retrieval_agent.graph.state import create_initial_state


def _state_with_hint(**hint) -> dict:
    state = create_initial_state("/create-deck about emagine")
    state["slash_dispatch_hint"] = hint
    return state


class TestBlockGating:
    """Hint absence → empty block; the agent's normal flow runs."""

    def test_no_hint_returns_empty(self) -> None:
        state = create_initial_state("hey there")
        assert _build_slash_dispatch_block(state) == ""

    def test_empty_hint_returns_empty(self) -> None:
        state = create_initial_state("/unknown-slash")
        state["slash_dispatch_hint"] = {}
        assert _build_slash_dispatch_block(state) == ""

    def test_hint_without_skill_id_returns_empty(self) -> None:
        # Defensive: hint shape from a future regression that drops
        # skill_id should not produce a misleading block.
        state = _state_with_hint(slash="/create-deck", topic="x")
        assert _build_slash_dispatch_block(state) == ""


class TestBlockContent:
    """When populated, the block names the skill and instructs research."""

    def test_block_names_skill_and_topic(self) -> None:
        state = _state_with_hint(
            slash="/create-deck",
            skill_id="powerpoint-deck",
            topic="about emagine",
            original_content="/create-deck about emagine",
        )
        block = _build_slash_dispatch_block(state)
        assert "<slash_dispatch>" in block
        assert "</slash_dispatch>" in block
        assert "powerpoint-deck" in block
        assert "/create-deck" in block
        assert "about emagine" in block

    def test_block_instructs_research_then_dispatch(self) -> None:
        state = _state_with_hint(
            slash="/create-deck",
            skill_id="powerpoint-deck",
            topic="Q4 OKRs",
        )
        block = _build_slash_dispatch_block(state)
        assert "MUST call" in block
        assert "powerpoint-deck" in block
        # Cadence steers the agent toward parallel research with bounded
        # iteration — narrow topics get one round, broad topics may get two.
        assert "PARALLEL" in block
        assert "second round" in block.lower()

    def test_block_carries_trust_boundary(self) -> None:
        state = _state_with_hint(
            slash="/create-deck",
            skill_id="powerpoint-deck",
            topic="about emagine",
        )
        block = _build_slash_dispatch_block(state)
        # Agent must not echo the slash command in its user-facing answer.
        assert "Do NOT reference" in block or "do not reference" in block.lower()

    def test_block_handles_no_topic(self) -> None:
        state = _state_with_hint(
            slash="/create-deck",
            skill_id="powerpoint-deck",
            topic="",
        )
        block = _build_slash_dispatch_block(state)
        assert "powerpoint-deck" in block
        assert "without a topic" in block

    def test_block_contains_structured_brief_template(self) -> None:
        # The agent fills this template in the skill's ``prompt`` arg.
        # Shifts fact-extraction out of the planner so the planner has
        # a single concern (slide design) — same SoC as planner-vs-renderer.
        state = _state_with_hint(
            slash="/create-deck",
            skill_id="powerpoint-deck",
            topic="about emagine",
        )
        block = _build_slash_dispatch_block(state)
        # Template field labels the agent must populate.
        assert "Topic:" in block
        assert "Audience:" in block
        assert "Key facts" in block
        assert "Suggested shape" in block
        assert "Open questions / gaps" in block

    def test_block_carries_scope_adaptive_sizing_guidance(self) -> None:
        # No hard char cap — narrow topics produce small briefs, broad
        # topics produce larger ones. The agent sizes to scope; the
        # template is a recommendation not a schema.
        state = _state_with_hint(
            slash="/create-deck",
            skill_id="powerpoint-deck",
            topic="anything",
        )
        block = _build_slash_dispatch_block(state)
        assert "Narrow topics" in block
        assert "Broad topics" in block
        assert "recommendation" in block.lower()
        assert "Paraphrase" in block or "paraphrase" in block.lower()

    def test_block_warns_against_raw_kb_excerpts(self) -> None:
        # Regression: previously the agent dumped 30k chars of raw KB
        # excerpts as ``prompt`` arg, forcing the planner to do
        # fact-extraction + slide-design in one Sonnet call (~50-60s).
        # The block must explicitly steer away from that.
        state = _state_with_hint(
            slash="/create-deck",
            skill_id="powerpoint-deck",
            topic="anything",
        )
        block = _build_slash_dispatch_block(state)
        assert "NOT raw KB excerpts" in block
        assert "Paraphrase" in block or "paraphrase" in block.lower()
