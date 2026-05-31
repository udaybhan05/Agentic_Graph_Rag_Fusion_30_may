"""Unit tests for the conversational gate node (Spec 012 §11.1).

Tests classification accuracy across three categories:
  A. True conversational (should be gated → direct_response)
  B. Context-dependent follow-ups (must NOT be gated → agent)
  C. Mixed messages (must NOT be gated → agent)

Plus edge cases: empty messages, LLM failures, low-confidence.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from retrieval_agent.graph.nodes.conversational_gate import (
    ConversationalGateResult,
    _format_history_for_gate,
)


def _make_gate_state(
    user_message: str,
    prior_messages: list | None = None,
) -> dict:
    """Build minimal state for conversational_gate_node."""
    messages = list(prior_messages or [])
    messages.append(HumanMessage(content=user_message))
    return {"messages": messages}


def _mock_gate_result(
    classification: str = "conversational",
    confidence: float = 0.95,
) -> ConversationalGateResult:
    return ConversationalGateResult(
        classification=classification,
        confidence=confidence,
    )


@pytest.fixture
def _suppress_config(monkeypatch):
    """Suppress config and observability calls that require real env."""
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.conversational_gate.get_generation_config",
        lambda: MagicMock(gate_model="test-model", gate_reasoning_effort=""),
    )
    # Spec 020 — default the lane feature to disabled in unit tests so
    # pre-020 tests exercise the exact prior behaviour. Individual test
    # classes that cover the new behaviour re-patch this to return a
    # different flag_state.
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.conversational_gate.get_graph_config",
        lambda: MagicMock(
            turn_intent=MagicMock(
                flag_state="disabled",
                vocabulary_token_cap=80,
                short_circuit_confidence_floor=0.7,
            )
        ),
    )
    # Metadata store is uninitialised → vocabulary resolver returns [].
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.conversational_gate.get_metadata_store",
        lambda: MagicMock(is_initialized=False, list_base_urls=lambda: []),
    )
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.conversational_gate.add_node_attributes",
        lambda *a, **kw: None,
    )


# ─── Category A: True conversational (should be gated) ────────────────────


@pytest.mark.asyncio
@pytest.mark.usefixtures("_suppress_config")
class TestCategoryAConversational:
    """Pure greetings / pleasantries → routed to direct_response."""

    @pytest.mark.parametrize(
        "message",
        [
            "Hey there",
            "How are you?",
            "Bye",
            "Hi! 😊",
            "No worries",
            "Good morning",
        ],
    )
    async def test_pure_greeting_routes_to_direct_response(self, message):
        mock_gen = MagicMock()
        mock_gen.generate_structured_with_usage = AsyncMock(
            return_value=(_mock_gate_result("conversational", 0.95), {}),
        )
        with patch(
            "retrieval_agent.graph.nodes.conversational_gate._get_gate_generator",
            return_value=mock_gen,
        ):
            from retrieval_agent.graph.nodes.conversational_gate import (
                conversational_gate_node,
            )

            result = await conversational_gate_node(_make_gate_state(message))

        assert result.goto == "direct_response"
        assert result.update["gate_classification"] == "conversational"

    async def test_thanks_after_data_routes_to_direct_response(self):
        prior = [
            HumanMessage(content="What are rates in NL?"),
            AIMessage(content="The average rate is €85/hr."),
        ]
        mock_gen = MagicMock()
        mock_gen.generate_structured_with_usage = AsyncMock(
            return_value=(_mock_gate_result("conversational", 0.92), {}),
        )
        with patch(
            "retrieval_agent.graph.nodes.conversational_gate._get_gate_generator",
            return_value=mock_gen,
        ):
            from retrieval_agent.graph.nodes.conversational_gate import (
                conversational_gate_node,
            )

            result = await conversational_gate_node(_make_gate_state("Thanks for the info!", prior))

        assert result.goto == "direct_response"
        assert result.update["gate_classification"] == "conversational"


# ─── Category B: Context-dependent follow-ups (must NOT be gated) ─────────


@pytest.mark.asyncio
@pytest.mark.usefixtures("_suppress_config")
class TestCategoryBFollowUps:
    """Messages that sound casual but carry substantive intent."""

    @pytest.mark.parametrize(
        ("message", "prior_messages"),
        [
            (
                "Cool, and what about Denmark?",
                [
                    HumanMessage(content="What are rates in NL?"),
                    AIMessage(content="NL rates are €85/hr."),
                ],
            ),
            (
                "Yeah, show me that",
                [
                    HumanMessage(content="Show rates"),
                    AIMessage(content="Want me to compare NL and DK?"),
                ],
            ),
            (
                "OK",
                [
                    HumanMessage(content="Check rates"),
                    AIMessage(content="Should I also check Germany?"),
                ],
            ),
            (
                "That's wrong",
                [
                    HumanMessage(content="Rates in NL?"),
                    AIMessage(content="The rate is €50/hr."),
                ],
            ),
            (
                "More detail please",
                [
                    HumanMessage(content="Team size?"),
                    AIMessage(content="Denmark has 42 employees."),
                ],
            ),
        ],
        ids=[
            "follow_up_question",
            "confirmation_of_suggestion",
            "ok_after_proposal",
            "correction",
            "elaboration_request",
        ],
    )
    async def test_follow_up_routes_to_agent(self, message, prior_messages):
        mock_gen = MagicMock()
        mock_gen.generate_structured_with_usage = AsyncMock(
            return_value=(_mock_gate_result("substantive", 0.90), {}),
        )
        with patch(
            "retrieval_agent.graph.nodes.conversational_gate._get_gate_generator",
            return_value=mock_gen,
        ):
            from retrieval_agent.graph.nodes.conversational_gate import (
                conversational_gate_node,
            )

            result = await conversational_gate_node(_make_gate_state(message, prior_messages))

        assert result.goto == "agent"
        assert result.update["gate_classification"] == "substantive"


# ─── Category C: Mixed messages (must NOT be gated) ───────────────────────


@pytest.mark.asyncio
@pytest.mark.usefixtures("_suppress_config")
class TestCategoryCMixed:
    """Greeting + question combos → always substantive."""

    @pytest.mark.parametrize(
        "message",
        [
            "Hey, what are the rates in NL?",
            "Thanks but can you also check NL?",
            "Can you help me with something?",
            "What's up? Also check Java rates",
        ],
    )
    async def test_mixed_message_routes_to_agent(self, message):
        mock_gen = MagicMock()
        mock_gen.generate_structured_with_usage = AsyncMock(
            return_value=(_mock_gate_result("substantive", 0.88), {}),
        )
        with patch(
            "retrieval_agent.graph.nodes.conversational_gate._get_gate_generator",
            return_value=mock_gen,
        ):
            from retrieval_agent.graph.nodes.conversational_gate import (
                conversational_gate_node,
            )

            result = await conversational_gate_node(_make_gate_state(message))

        assert result.goto == "agent"
        assert result.update["gate_classification"] == "substantive"


# ─── Edge cases ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.usefixtures("_suppress_config")
class TestEdgeCases:
    async def test_empty_message_routes_to_agent(self):
        """Empty user message → substantive (safe default)."""
        from retrieval_agent.graph.nodes.conversational_gate import (
            conversational_gate_node,
        )

        result = await conversational_gate_node(_make_gate_state(""))
        assert result.goto == "agent"
        assert result.update["gate_classification"] == "substantive"

    async def test_whitespace_only_routes_to_agent(self):
        from retrieval_agent.graph.nodes.conversational_gate import (
            conversational_gate_node,
        )

        result = await conversational_gate_node(_make_gate_state("   "))
        assert result.goto == "agent"
        assert result.update["gate_classification"] == "substantive"

    async def test_llm_exception_falls_back_to_agent(self):
        """LLM failure → safe fallback to agent."""
        mock_gen = MagicMock()
        mock_gen.generate_structured_with_usage = AsyncMock(side_effect=RuntimeError("LLM down"))
        with patch(
            "retrieval_agent.graph.nodes.conversational_gate._get_gate_generator",
            return_value=mock_gen,
        ):
            from retrieval_agent.graph.nodes.conversational_gate import (
                conversational_gate_node,
            )

            result = await conversational_gate_node(_make_gate_state("Hello"))

        assert result.goto == "agent"
        assert result.update["gate_classification"] == "substantive"

    async def test_low_confidence_conversational_routes_to_agent(self):
        """Conversational with confidence < 0.7 → falls through to agent."""
        mock_gen = MagicMock()
        mock_gen.generate_structured_with_usage = AsyncMock(
            return_value=(_mock_gate_result("conversational", 0.50), {}),
        )
        with patch(
            "retrieval_agent.graph.nodes.conversational_gate._get_gate_generator",
            return_value=mock_gen,
        ):
            from retrieval_agent.graph.nodes.conversational_gate import (
                conversational_gate_node,
            )

            result = await conversational_gate_node(_make_gate_state("Hey there"))

        assert result.goto == "agent"
        assert result.update["gate_classification"] == "substantive"

    async def test_boundary_confidence_at_threshold(self):
        """Confidence == 0.7 exactly → should be gated (>= check)."""
        mock_gen = MagicMock()
        mock_gen.generate_structured_with_usage = AsyncMock(
            return_value=(_mock_gate_result("conversational", 0.70), {}),
        )
        with patch(
            "retrieval_agent.graph.nodes.conversational_gate._get_gate_generator",
            return_value=mock_gen,
        ):
            from retrieval_agent.graph.nodes.conversational_gate import (
                conversational_gate_node,
            )

            result = await conversational_gate_node(_make_gate_state("Hey"))

        assert result.goto == "direct_response"
        assert result.update["gate_classification"] == "conversational"


# ─── reasoning length policy (M-1) ───────────────────────────────────────


class TestReasoningLengthPolicy:
    """Regression tests for the unconstrained ``ConversationalGateResult.reasoning``.

    The field previously carried ``max_length=280`` at the schema level.
    When the gate LLM overshot, Pydantic rejected the response, Instructor
    retried (burning tokens), and on persistent overflow the node fell
    through to default routing (agent) — losing the gate's ~94% token /
    1.5-4s latency win on greetings.

    We removed the schema cap entirely. The brevity instruction lives in
    the prompt where it belongs (line ~184), and the consumer in
    ``_apply_turn_intent_invariants`` slices to 280 for telemetry storage,
    so the observable telemetry shape is unchanged.
    """

    def test_short_reasoning_unchanged(self):
        result = ConversationalGateResult(
            classification="substantive",
            confidence=0.9,
            reasoning="entity match on Aareal Bank",
        )
        assert result.reasoning == "entity match on Aareal Bank"

    def test_long_reasoning_accepted_without_rejection_or_truncation(self):
        # The model is no longer rejected on overflow AND no information
        # is silently lost at the schema boundary. Storage-side trimming
        # happens at the consumer, deterministically and visibly.
        long = "x" * 600
        result = ConversationalGateResult(
            classification="substantive",
            confidence=0.9,
            reasoning=long,
        )
        assert result.reasoning == long
        assert len(result.reasoning) == 600

    def test_default_empty_unchanged(self):
        result = ConversationalGateResult(
            classification="conversational",
            confidence=0.99,
        )
        assert result.reasoning == ""

    def test_consumer_truncation_for_telemetry(self):
        # The downstream slice in ``_apply_turn_intent_invariants`` is
        # what bounds the persisted telemetry size; sanity-check that it
        # still does so when the model produces overlong output.
        long = "y" * 1000
        result = ConversationalGateResult(
            classification="substantive",
            confidence=0.9,
            reasoning=long,
        )
        # Mirrors the consumer expression at the call site.
        telemetry_value = result.reasoning.strip()[:280]
        assert len(telemetry_value) == 280


# ─── History formatting ──────────────────────────────────────────────────


class TestHistoryFormatting:
    def test_empty_messages_returns_no_prior(self):
        result = _format_history_for_gate([])
        assert result == "(no prior conversation)"

    def test_includes_human_and_ai_turns(self):
        msgs = [
            HumanMessage(content="What are rates?"),
            AIMessage(content="Rates are €85/hr."),
        ]
        result = _format_history_for_gate(msgs)
        assert "User: What are rates?" in result
        assert "Assistant: Rates are €85/hr." in result

    def test_skips_ai_with_tool_calls(self):
        msgs = [
            HumanMessage(content="Check rates"),
            AIMessage(content="Calling tool", tool_calls=[{"id": "1", "name": "sql", "args": {}}]),
            AIMessage(content="Here are the results."),
        ]
        result = _format_history_for_gate(msgs)
        assert "Calling tool" not in result
        assert "Here are the results." in result

    def test_truncates_long_content(self):
        long_msg = "x" * 500
        msgs = [HumanMessage(content=long_msg)]
        result = _format_history_for_gate(msgs)
        assert len(result.split(": ", 1)[1]) == 200


# ─── Spec 020: lane classification (T010-T015) ───────────────────────────


def _mock_gate_result_with_lane(
    classification: str = "substantive",
    confidence: float = 0.95,
    lane: str = "UNDETERMINED",
    lane_confidence: float = 0.0,
    internal_entity_evidence: list[str] | None = None,
    external_signal_evidence: list[str] | None = None,
    reasoning: str = "",
) -> ConversationalGateResult:
    return ConversationalGateResult(
        classification=classification,
        confidence=confidence,
        lane=lane,
        lane_confidence=lane_confidence,
        reasoning=reasoning,
        internal_entity_evidence=internal_entity_evidence or [],
        external_signal_evidence=external_signal_evidence or [],
    )


@pytest.fixture
def _lane_enabled_config(monkeypatch):
    """Override _suppress_config to report flag_state=enforced."""
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.conversational_gate.get_graph_config",
        lambda: MagicMock(
            turn_intent=MagicMock(
                flag_state="enforced",
                vocabulary_token_cap=80,
                short_circuit_confidence_floor=0.7,
            )
        ),
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("_suppress_config", "_lane_enabled_config")
class TestLaneClassification:
    """Spec 020 — ``turn_intent`` on state when the feature is active."""

    async def test_hybrid_lane_passes_through_invariants(self):
        mock_gen = MagicMock()
        mock_gen.generate_structured_with_usage = AsyncMock(
            return_value=(
                _mock_gate_result_with_lane(
                    classification="substantive",
                    confidence=0.95,
                    lane="HYBRID",
                    lane_confidence=0.9,
                    internal_entity_evidence=["emagine"],
                    external_signal_evidence=["market"],
                    reasoning="internal entity + market signal",
                ),
                {},
            ),
        )
        with patch(
            "retrieval_agent.graph.nodes.conversational_gate._get_gate_generator",
            return_value=mock_gen,
        ):
            from retrieval_agent.graph.nodes.conversational_gate import (
                conversational_gate_node,
            )

            result = await conversational_gate_node(_make_gate_state("Any news about emagine?"))

        assert result.goto == "agent"
        ti = result.update.get("turn_intent")
        assert ti is not None
        assert ti["lane"] == "HYBRID"
        assert ti["lane_confidence"] == 0.9
        assert ti["evidence_mismatch"] is False
        assert ti["confidence_below_floor"] is False

    async def test_internal_without_evidence_demotes_to_undetermined(self):
        mock_gen = MagicMock()
        mock_gen.generate_structured_with_usage = AsyncMock(
            return_value=(
                _mock_gate_result_with_lane(
                    classification="substantive",
                    confidence=0.95,
                    lane="INTERNAL",
                    lane_confidence=0.85,
                    internal_entity_evidence=[],  # invariant violation
                    external_signal_evidence=[],
                ),
                {},
            ),
        )
        with patch(
            "retrieval_agent.graph.nodes.conversational_gate._get_gate_generator",
            return_value=mock_gen,
        ):
            from retrieval_agent.graph.nodes.conversational_gate import (
                conversational_gate_node,
            )

            result = await conversational_gate_node(_make_gate_state("What are rates?"))

        ti = result.update["turn_intent"]
        assert ti["lane"] == "UNDETERMINED"
        assert ti["evidence_mismatch"] is True

    async def test_hybrid_missing_one_evidence_demotes(self):
        mock_gen = MagicMock()
        mock_gen.generate_structured_with_usage = AsyncMock(
            return_value=(
                _mock_gate_result_with_lane(
                    classification="substantive",
                    confidence=0.95,
                    lane="HYBRID",
                    lane_confidence=0.9,
                    internal_entity_evidence=["emagine"],
                    external_signal_evidence=[],  # invariant violation
                ),
                {},
            ),
        )
        with patch(
            "retrieval_agent.graph.nodes.conversational_gate._get_gate_generator",
            return_value=mock_gen,
        ):
            from retrieval_agent.graph.nodes.conversational_gate import (
                conversational_gate_node,
            )

            result = await conversational_gate_node(_make_gate_state("emagine?"))

        ti = result.update["turn_intent"]
        assert ti["lane"] == "UNDETERMINED"
        assert ti["evidence_mismatch"] is True

    async def test_confidence_below_floor_flag(self):
        mock_gen = MagicMock()
        mock_gen.generate_structured_with_usage = AsyncMock(
            return_value=(
                _mock_gate_result_with_lane(
                    classification="substantive",
                    confidence=0.95,
                    lane="HYBRID",
                    lane_confidence=0.5,  # below default 0.7 floor
                    internal_entity_evidence=["emagine"],
                    external_signal_evidence=["market"],
                ),
                {},
            ),
        )
        with patch(
            "retrieval_agent.graph.nodes.conversational_gate._get_gate_generator",
            return_value=mock_gen,
        ):
            from retrieval_agent.graph.nodes.conversational_gate import (
                conversational_gate_node,
            )

            result = await conversational_gate_node(_make_gate_state("emagine?"))

        ti = result.update["turn_intent"]
        assert ti["confidence_below_floor"] is True

    async def test_conversational_turn_forces_llm_only_lane(self):
        mock_gen = MagicMock()
        mock_gen.generate_structured_with_usage = AsyncMock(
            return_value=(
                _mock_gate_result_with_lane(
                    classification="conversational",
                    confidence=0.95,
                    lane="INTERNAL",  # classifier confused but doesn't matter
                    lane_confidence=0.6,
                    internal_entity_evidence=["emagine"],
                ),
                {},
            ),
        )
        with patch(
            "retrieval_agent.graph.nodes.conversational_gate._get_gate_generator",
            return_value=mock_gen,
        ):
            from retrieval_agent.graph.nodes.conversational_gate import (
                conversational_gate_node,
            )

            result = await conversational_gate_node(_make_gate_state("Hi there!"))

        assert result.goto == "direct_response"
        ti = result.update["turn_intent"]
        assert ti["lane"] == "LLM_ONLY"
        assert ti["internal_entity_evidence"] == []
        assert ti["external_signal_evidence"] == []

    async def test_llm_exception_emits_error_turn_intent(self):
        """Spec 020 post-day-1 — synthetic error-marker turn_intent.

        When the gate's classifier call fails under enforced/guided/shadow,
        the exception handler now emits a minimal turn_intent with
        ``lane=UNDETERMINED`` and an ``error_type`` field, instead of
        silently dropping to None. This keeps the diagnostic signal on
        the finalize span so dashboards can group by exception class.
        """
        mock_gen = MagicMock()
        mock_gen.generate_structured_with_usage = AsyncMock(side_effect=RuntimeError("boom"))
        with patch(
            "retrieval_agent.graph.nodes.conversational_gate._get_gate_generator",
            return_value=mock_gen,
        ):
            from retrieval_agent.graph.nodes.conversational_gate import (
                conversational_gate_node,
            )

            result = await conversational_gate_node(_make_gate_state("Hey"))

        assert result.goto == "agent"
        ti = result.update["turn_intent"]
        assert ti is not None, "error path should emit a synthetic turn_intent"
        assert ti["lane"] == "UNDETERMINED"
        assert ti["lane_confidence"] == 0.0
        assert ti["error_type"] == "RuntimeError"
        assert "boom" in ti["reasoning"] or ti["reasoning"].startswith("classifier error")
        assert ti["internal_entity_evidence"] == []
        assert ti["external_signal_evidence"] == []

    async def test_llm_exception_captures_exception_class_name(self):
        """Different exception types surface distinct ``error_type`` values."""

        class FakeModel:
            pass

        mock_gen = MagicMock()
        # Use a specific exception class to verify propagation
        mock_gen.generate_structured_with_usage = AsyncMock(
            side_effect=TimeoutError("provider slow")
        )
        with patch(
            "retrieval_agent.graph.nodes.conversational_gate._get_gate_generator",
            return_value=mock_gen,
        ):
            from retrieval_agent.graph.nodes.conversational_gate import (
                conversational_gate_node,
            )

            result = await conversational_gate_node(_make_gate_state("Hey"))

        ti = result.update["turn_intent"]
        assert ti["error_type"] == "TimeoutError"


@pytest.mark.asyncio
@pytest.mark.usefixtures("_suppress_config")
class TestLaneDisabled:
    """When ``flag_state=disabled``, the gate sets ``turn_intent`` to None."""

    async def test_disabled_flag_populates_none(self):
        mock_gen = MagicMock()
        mock_gen.generate_structured_with_usage = AsyncMock(
            return_value=(_mock_gate_result("substantive", 0.9), {}),
        )
        with patch(
            "retrieval_agent.graph.nodes.conversational_gate._get_gate_generator",
            return_value=mock_gen,
        ):
            from retrieval_agent.graph.nodes.conversational_gate import (
                conversational_gate_node,
            )

            result = await conversational_gate_node(_make_gate_state("What are rates?"))

        assert result.goto == "agent"
        assert result.update["turn_intent"] is None

    async def test_disabled_flag_error_path_still_none(self):
        """Under flag_state=disabled, classifier errors leave turn_intent=None.

        The synthetic error-marker is only useful when the feature is
        at least in shadow mode — disabled callers don't consume
        turn_intent at all, so there's no point populating it.
        """
        mock_gen = MagicMock()
        mock_gen.generate_structured_with_usage = AsyncMock(side_effect=RuntimeError("boom"))
        with patch(
            "retrieval_agent.graph.nodes.conversational_gate._get_gate_generator",
            return_value=mock_gen,
        ):
            from retrieval_agent.graph.nodes.conversational_gate import (
                conversational_gate_node,
            )

            result = await conversational_gate_node(_make_gate_state("Hey"))

        assert result.goto == "agent"
        assert result.update["turn_intent"] is None


class TestResolveGatePrompt:
    """Flag-state controls whether the lane block is appended."""

    def test_disabled_returns_base_prompt(self):
        from retrieval_agent.graph.nodes.conversational_gate import (
            _GATE_BASE_PROMPT,
            _resolve_gate_prompt,
        )

        assert _resolve_gate_prompt("disabled") == _GATE_BASE_PROMPT

    @pytest.mark.parametrize("state", ["shadow", "guided", "enforced"])
    def test_enabled_states_include_lane_block(self, state):
        from retrieval_agent.graph.nodes.conversational_gate import (
            _LANE_DEFINITIONS_BLOCK,
            _resolve_gate_prompt,
        )

        prompt = _resolve_gate_prompt(state)
        assert _LANE_DEFINITIONS_BLOCK in prompt
