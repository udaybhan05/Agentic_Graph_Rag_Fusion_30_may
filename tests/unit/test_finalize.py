"""Tests for the deterministic finalize_node (Spec 017)."""

import time
from unittest.mock import patch

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from retrieval_agent.graph.nodes.finalize import (
    _compute_confidence_fields,
    _count_sources,
    _slice_current_turn_tool_metas,
    _summarise_tool_metas,
    finalize_node,
    parse_agent_metadata,
)
from retrieval_agent.graph.state import ExecutionMeta

# ---------------------------------------------------------------------------
# _summarise_tool_metas + meta-aware deterministic confidence
# ---------------------------------------------------------------------------


class TestSummariseToolMetas:
    def test_empty_input_returns_zeros(self) -> None:
        assert _summarise_tool_metas([]) == (0.0, False, 0)
        assert _summarise_tool_metas(None) == (0.0, False, 0)

    def test_aggregates_max_relevance_and_success_count(self) -> None:
        metas = [
            {
                "status": "success",
                "is_empty": False,
                "max_relevance_score": 0.45,
                "has_errors": False,
            },
            {
                "status": "success",
                "is_empty": False,
                "max_relevance_score": 0.82,
                "has_errors": False,
            },
            {"status": "empty", "is_empty": True, "max_relevance_score": 0.0, "has_errors": False},
        ]
        max_rel, has_err, success = _summarise_tool_metas(metas)
        assert max_rel == 0.82
        assert has_err is False
        assert success == 2

    def test_marks_errors_when_any_tool_failed(self) -> None:
        metas = [
            {
                "status": "success",
                "is_empty": False,
                "max_relevance_score": 0.5,
                "has_errors": False,
            },
            {"status": "error", "is_empty": True, "max_relevance_score": 0.0, "has_errors": True},
        ]
        _, has_err, _ = _summarise_tool_metas(metas)
        assert has_err is True


class TestSliceCurrentTurnToolMetas:
    """Regression pin for the cumulative-state bug: a *prior* turn's
    failed tool meta was poisoning *this* turn's confidence verdict
    because ``state["tool_output_metas"]`` is append-only across the
    whole thread. The slice helper takes only the trailing N entries,
    where N matches the current turn's tool-call count.
    """

    def _ai(self, n_calls: int) -> AIMessage:
        return AIMessage(
            content="",
            tool_calls=[
                {"name": "domain_search", "args": {}, "id": f"c{i}"} for i in range(n_calls)
            ],
        )

    def test_returns_only_current_turn_metas(self) -> None:
        # Prior turn: 1 failed tool. Current turn: 1 successful tool.
        cumulative = [
            {"tool_id": "powerpoint-deck", "status": "error", "has_errors": True},
            {"tool_id": "domain_search", "status": "success", "has_errors": False},
        ]
        turn_messages = [HumanMessage(content="?"), self._ai(1)]

        sliced = _slice_current_turn_tool_metas(turn_messages, cumulative)

        assert len(sliced) == 1
        assert sliced[0]["tool_id"] == "domain_search"
        assert sliced[0]["has_errors"] is False

    def test_zero_tool_calls_returns_empty(self) -> None:
        cumulative = [{"tool_id": "x", "status": "error", "has_errors": True}]
        turn_messages = [HumanMessage(content="hi"), AIMessage(content="hi back")]

        assert _slice_current_turn_tool_metas(turn_messages, cumulative) == []

    def test_handles_empty_or_missing_metas(self) -> None:
        turn_messages = [HumanMessage(content="?"), self._ai(2)]

        assert _slice_current_turn_tool_metas(turn_messages, None) == []
        assert _slice_current_turn_tool_metas(turn_messages, []) == []

    def test_multi_round_turn_takes_all_current_metas(self) -> None:
        # Prior turn: 1 meta. Current turn: 2 rounds × (1, 2) calls = 3 metas.
        cumulative = [
            {"tool_id": "prior", "status": "error", "has_errors": True},
            {"tool_id": "round1_a", "status": "success", "has_errors": False},
            {"tool_id": "round2_a", "status": "success", "has_errors": False},
            {"tool_id": "round2_b", "status": "success", "has_errors": False},
        ]
        turn_messages = [HumanMessage(content="?"), self._ai(1), self._ai(2)]

        sliced = _slice_current_turn_tool_metas(turn_messages, cumulative)

        assert [m["tool_id"] for m in sliced] == ["round1_a", "round2_a", "round2_b"]
        assert all(not m["has_errors"] for m in sliced)


class TestComputeConfidenceWithMetas:
    """Pin the new meta-aware deterministic verdicts (replaces the old
    catch-all 'medium / partial / Tools returned sources but agent did
    not self-report confidence' string the FE tooltip used to show)."""

    def test_strong_relevance_yields_fully_grounded(self) -> None:
        conf, ground, reason = _compute_confidence_fields(
            None,
            None,
            "",
            final_answer_present=True,
            source_count=2,
            tool_rounds=1,
            gate_classification="substantive",
            tool_output_metas=[
                {
                    "status": "success",
                    "is_empty": False,
                    "max_relevance_score": 0.85,
                    "has_errors": False,
                },
            ],
        )
        assert conf == "medium"
        assert ground == "fully_grounded"
        assert "0.85" in reason

    def test_moderate_relevance_yields_partial(self) -> None:
        conf, ground, reason = _compute_confidence_fields(
            None,
            None,
            "",
            final_answer_present=True,
            source_count=1,
            tool_rounds=1,
            gate_classification="substantive",
            tool_output_metas=[
                {
                    "status": "success",
                    "is_empty": False,
                    "max_relevance_score": 0.62,
                    "has_errors": False,
                },
            ],
        )
        assert conf == "medium"
        assert ground == "partial"
        assert "0.62" in reason

    def test_tool_errors_demote_to_low(self) -> None:
        conf, ground, reason = _compute_confidence_fields(
            None,
            None,
            "",
            final_answer_present=True,
            source_count=1,
            tool_rounds=2,
            gate_classification="substantive",
            tool_output_metas=[
                {
                    "status": "success",
                    "is_empty": False,
                    "max_relevance_score": 0.7,
                    "has_errors": False,
                },
                {
                    "status": "error",
                    "is_empty": True,
                    "max_relevance_score": 0.0,
                    "has_errors": True,
                },
            ],
        )
        assert conf == "low"
        assert ground == "partial"
        assert "errors" in reason

    def test_no_metas_falls_back_to_legacy_medium_partial(self) -> None:
        conf, ground, _ = _compute_confidence_fields(
            None,
            None,
            "",
            final_answer_present=True,
            source_count=1,
            tool_rounds=1,
            gate_classification="substantive",
            tool_output_metas=None,
        )
        assert conf == "medium"
        assert ground == "partial"


class TestSkillDispatchConfidence:
    """Skill turns bypass the judge (FR-019). Confidence comes from the
    skill's structural signals (Pydantic-validated planner + byte-
    deterministic renderer), not retrieval relevance — which would
    structurally cap at ``medium`` (the legacy fallback's anti-judge
    guard). PDF traces 2026-04-30 showed every successful skill turn
    rated medium; this branch promotes them correctly."""

    def test_artifact_emission_yields_high_fully_grounded(self) -> None:
        # plan_id present + status=success → planner emitted a
        # validated plan AND renderer produced an artifact. Structurally
        # stronger than any retrieval-relevance score.
        conf, ground, reason = _compute_confidence_fields(
            None,
            None,
            "",
            final_answer_present=True,
            source_count=0,  # skills don't accumulate retrieval sources
            tool_rounds=1,
            gate_classification="substantive",
            tool_output_metas=[
                {
                    "status": "success",
                    "plan_id": "plan-abc-123",
                    "max_relevance_score": 0.0,
                    "has_errors": False,
                    "is_empty": False,
                },
            ],
            was_skill_dispatch=True,
        )
        assert conf == "high"
        assert ground == "fully_grounded"
        assert "Pydantic" in reason or "deterministic" in reason

    def test_clarification_refusal_yields_medium_not_applicable(self) -> None:
        # status=needs_clarification → patcher refused with structured
        # suggestions. UX handled cleanly; no artifact yet.
        conf, ground, reason = _compute_confidence_fields(
            None,
            None,
            "",
            final_answer_present=True,
            source_count=0,
            tool_rounds=1,
            gate_classification="substantive",
            tool_output_metas=[
                {
                    "status": "needs_clarification",
                    "plan_id": None,
                    "has_errors": False,
                    "is_empty": False,
                },
            ],
            was_skill_dispatch=True,
        )
        assert conf == "medium"
        assert ground == "not_applicable"
        assert "clarification" in reason.lower()

    def test_skill_error_falls_through_to_legacy(self) -> None:
        # Skill error / empty → legacy path handles. With source_count=0
        # the legacy path returns low/partial.
        conf, ground, _ = _compute_confidence_fields(
            None,
            None,
            "",
            final_answer_present=True,
            source_count=0,
            tool_rounds=1,
            gate_classification="substantive",
            tool_output_metas=[
                {
                    "status": "error",
                    "has_errors": True,
                    "is_empty": True,
                },
            ],
            was_skill_dispatch=True,
        )
        # Legacy path: source_count=0 → low/partial
        assert conf == "low"
        assert ground == "partial"

    def test_non_skill_turn_does_not_promote(self) -> None:
        # Same meta shape but was_skill_dispatch=False → must NOT
        # promote, even with a plan_id-like field present (defensive
        # against accidental field bleed).
        conf, ground, _ = _compute_confidence_fields(
            None,
            None,
            "",
            final_answer_present=True,
            source_count=2,
            tool_rounds=1,
            gate_classification="substantive",
            tool_output_metas=[
                {
                    "status": "success",
                    "plan_id": "plan-abc-123",
                    "max_relevance_score": 0.85,
                    "has_errors": False,
                    "is_empty": False,
                },
            ],
            was_skill_dispatch=False,
        )
        # Legacy retrieval path — capped at medium
        assert conf == "medium"

    def test_envelope_self_declaration_overridden_by_skill_signal(self) -> None:
        # When skill emits an artifact, the structural signal is the
        # source of truth — even if the LLM self-declared "low" in
        # boilerplate, the planner+renderer structural guarantees win.
        conf, ground, _ = _compute_confidence_fields(
            "low",  # agent self-declared
            "partial",
            "I'm not sure",
            final_answer_present=True,
            source_count=0,
            tool_rounds=1,
            gate_classification="substantive",
            tool_output_metas=[
                {
                    "status": "success",
                    "plan_id": "plan-abc-123",
                    "is_empty": False,
                    "has_errors": False,
                },
            ],
            was_skill_dispatch=True,
        )
        assert conf == "high"
        assert ground == "fully_grounded"


# ---------------------------------------------------------------------------
# _count_sources
# ---------------------------------------------------------------------------


class TestCountSources:
    """Source count drives the ``source_count == 0`` fallback-confidence branch."""

    def _tm(self, name: str, content: str = "x") -> ToolMessage:
        return ToolMessage(content=content, name=name, tool_call_id=f"tc-{name}")

    def test_counts_retrieval_tool_messages(self):
        msgs = [
            HumanMessage(content="Q"),
            self._tm("perplexity_search"),
            self._tm("weaviate_search"),
            AIMessage(content="A"),
        ]
        assert _count_sources(msgs) == 2

    def test_excludes_non_retrieval_tool_messages(self):
        # ``analyze_and_plan`` (internal reasoning) and
        # ``request_clarification`` (UI card) must not inflate source_count.
        msgs = [
            HumanMessage(content="Q"),
            self._tm("perplexity_search"),
            self._tm("analyze_and_plan"),
            self._tm("request_clarification"),
            AIMessage(content="A"),
        ]
        assert _count_sources(msgs) == 1

    def test_returns_zero_for_only_non_retrieval_tools(self):
        # Regression guard: a turn that called only non-retrieval tools
        # must keep ``source_count == 0`` so the fallback-confidence
        # ``low / partial`` branch remains reachable.
        msgs = [
            HumanMessage(content="Q"),
            self._tm("request_clarification"),
            AIMessage(content="A"),
        ]
        assert _count_sources(msgs) == 0


# ---------------------------------------------------------------------------
# parse_agent_metadata
# ---------------------------------------------------------------------------


class TestParseAgentMetadata:
    def test_parses_valid_tag(self):
        content = (
            "Here is the answer.\n\n"
            "<agent_metadata>\n"
            "<confidence>high</confidence>\n"
            "<grounding>fully_grounded</grounding>\n"
            "<reasoning>All claims cited from tool [1].</reasoning>\n"
            "</agent_metadata>"
        )
        conf, grounding, reason = parse_agent_metadata(content)
        assert conf == "high"
        assert grounding == "fully_grounded"
        assert reason == "All claims cited from tool [1]."

    def test_missing_tag_returns_none(self):
        assert parse_agent_metadata("Just a plain answer") == (None, None, "")

    def test_malformed_tag_returns_none(self):
        content = "<agent_metadata>\n<confidence>high\n</agent_metadata>"
        assert parse_agent_metadata(content) == (None, None, "")

    def test_invalid_confidence_value_rejected(self):
        content = (
            "<agent_metadata>"
            "<confidence>very_high</confidence>"
            "<grounding>fully_grounded</grounding>"
            "<reasoning>x</reasoning>"
            "</agent_metadata>"
        )
        conf, grounding, _ = parse_agent_metadata(content)
        assert conf is None
        assert grounding == "fully_grounded"

    def test_case_insensitive(self):
        content = (
            "<AGENT_METADATA>"
            "<Confidence>HIGH</Confidence>"
            "<Grounding>Fully_Grounded</Grounding>"
            "<Reasoning>x</Reasoning>"
            "</AGENT_METADATA>"
        )
        conf, grounding, _ = parse_agent_metadata(content)
        assert conf == "high"
        assert grounding == "fully_grounded"

    def test_reasoning_truncated(self):
        long_reason = "x" * 500
        content = (
            f"<agent_metadata>"
            f"<confidence>low</confidence>"
            f"<grounding>partial</grounding>"
            f"<reasoning>{long_reason}</reasoning>"
            f"</agent_metadata>"
        )
        _, _, reason = parse_agent_metadata(content)
        assert len(reason) <= 200


# ---------------------------------------------------------------------------
# finalize_node
# ---------------------------------------------------------------------------


@pytest.fixture
def attrs_patched():
    """Silence Phoenix span attribute writes AND disable the parallel judge.

    The deterministic-fallback tests in this file assert on the values
    produced by ``_compute_confidence_fields``.  When the judge is enabled
    it overrides those values with its own verdict, so we disable it here
    via a stub ``JudgeConfig`` (``enabled=False``).
    """
    from retrieval_agent.core.config import JudgeConfig

    disabled = JudgeConfig(enabled=False)
    with (
        patch("retrieval_agent.graph.nodes.finalize.add_node_attributes"),
        patch(
            "retrieval_agent.graph.nodes.finalize.get_judge_config",
            return_value=disabled,
        ),
    ):
        yield


def _base_state(messages: list) -> dict:
    return {
        "messages": messages,
        "tool_rounds": 0,
        "errors": [],
        "tool_output_metas": [],
        "_graph_start_time": time.monotonic() - 0.5,
        "_tool_latency_ms": 100,
        "user_context": {},
        "tools": [],
    }


class TestFinalizeNodeMetadataParsing:
    @pytest.mark.asyncio
    async def test_uses_agent_metadata_tag(self, attrs_patched):
        answer = (
            "Java rate in NL is €750/day [1].\n\n"
            "<agent_metadata>"
            "<confidence>high</confidence>"
            "<grounding>fully_grounded</grounding>"
            "<reasoning>Cited SQL tool result.</reasoning>"
            "</agent_metadata>"
        )
        state = _base_state(
            [
                HumanMessage(content="java rate NL?"),
                AIMessage(
                    content=answer,
                    usage_metadata={
                        "input_tokens": 10,
                        "output_tokens": 5,
                        "total_tokens": 15,
                    },
                ),
            ]
        )
        state["tool_rounds"] = 1
        result = await finalize_node(state, config={})
        meta = result["execution_meta"]
        assert meta["confidence"] == "high"
        assert meta["grounding"] == "fully_grounded"
        assert "SQL" in meta["confidence_reason"] or meta["confidence_reason"]

    @pytest.mark.asyncio
    async def test_direct_response_without_tools(self, attrs_patched):
        """No tools + missing tag → medium / not_applicable (creative/conversational)."""
        state = _base_state(
            [
                HumanMessage(content="Hi!"),
                AIMessage(content="Hello! How can I help you today?"),
            ]
        )
        result = await finalize_node(state, config={})
        meta = result["execution_meta"]
        assert meta["confidence"] == "medium"
        assert meta["grounding"] == "not_applicable"
        assert meta["intent_type"] == "general"

    @pytest.mark.asyncio
    async def test_tools_but_missing_tag_fallback(self, attrs_patched):
        """Tools used + sources available + missing tag → medium / partial."""
        state = _base_state(
            [
                HumanMessage(content="What's in the KB?"),
                AIMessage(content="", tool_calls=[{"id": "1", "name": "x", "args": {}}]),
                ToolMessage(content="result data", name="x", tool_call_id="1"),
                AIMessage(content="The KB says stuff."),
            ]
        )
        state["tool_rounds"] = 1
        result = await finalize_node(state, config={})
        meta = result["execution_meta"]
        assert meta["confidence"] == "medium"
        assert meta["grounding"] == "partial"

    @pytest.mark.asyncio
    async def test_tools_zero_sources_missing_tag(self, attrs_patched):
        """Tools invoked but no ToolMessages returned → low / partial fallback.

        ``tool_rounds`` is derived from the current turn's messages (not
        the thread-cumulative state reducer) so the AIMessage carrying
        the tool_call must be present to reproduce the "tools tried,
        zero sources" heuristic. The state-level ``tool_rounds`` is
        deliberately set to a higher cumulative number to confirm the
        reducer value does NOT override the per-turn derivation.
        """
        state = _base_state(
            [
                HumanMessage(content="What?"),
                AIMessage(content="", tool_calls=[{"id": "1", "name": "x", "args": {}}]),
                AIMessage(content="I could not find anything."),
            ]
        )
        state["tool_rounds"] = 2
        result = await finalize_node(state, config={})
        meta = result["execution_meta"]
        assert meta["tool_rounds"] == 1
        assert meta["confidence"] == "low"
        assert meta["grounding"] == "partial"


class TestFinalizeNodePersonaFields:
    @pytest.mark.asyncio
    async def test_includes_template_fields_when_present(self, attrs_patched):
        state = _base_state(
            [
                HumanMessage(content="q"),
                AIMessage(
                    content="a",
                    usage_metadata={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
                ),
            ]
        )
        state["user_context"] = {
            "template_id": "tpl-abc",
            "template_name": "Legal Expert",
        }
        result = await finalize_node(state, config={})
        meta = result["execution_meta"]
        assert meta["template_id"] == "tpl-abc"
        assert meta["template_name"] == "Legal Expert"

    @pytest.mark.asyncio
    async def test_defaults_to_empty_strings(self, attrs_patched):
        state = _base_state(
            [
                HumanMessage(content="q"),
                AIMessage(
                    content="a",
                    usage_metadata={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
                ),
            ]
        )
        state["user_context"] = {"user_id": "u-1"}
        result = await finalize_node(state, config={})
        meta = result["execution_meta"]
        assert meta["template_id"] == ""
        assert meta["template_name"] == ""


class TestExecutionMetaTypedDict:
    def test_accepts_spec_017_fields(self):
        meta: ExecutionMeta = ExecutionMeta(
            confidence="high",
            grounding="fully_grounded",
            template_id="tpl-123",
            template_name="x",
        )
        assert meta["confidence"] == "high"
        assert meta["grounding"] == "fully_grounded"


# ---------------------------------------------------------------------------
# Spec 024 Track C — plan_record block must never crash finalize.
#
# Build 95343 (post-merge of PR 22085) failed the post-deploy
# acceptance gate ``confidence_coverage 0/6`` because an exception in
# the new plan-record loop escaped finalize and triggered the outer
# ``except Exception`` that returns ``{"execution_meta": {}}``. The
# observable symptom is ``confidence_score: null`` on every response.
#
# These tests pin: when ``record_plan`` raises (any reason), finalize
# still returns a populated ExecutionMeta with ``confidence_score`` as
# a non-None float, matching the deterministic-fallback contract.
# ---------------------------------------------------------------------------


class _FakeStore:
    """Minimal store stub. ``aput`` is a coroutine returning None unless
    overridden by the test (via patch on ``record_plan``)."""

    async def aput(self, *args, **kwargs):
        return None

    async def aget(self, *args, **kwargs):
        return None


class TestFinalizeSurvivesPlanRecordFailure:
    @pytest.mark.asyncio
    async def test_record_plan_exception_does_not_zero_out_confidence(self, attrs_patched):
        """If ``record_plan`` raises, finalize MUST still return a
        populated ExecutionMeta with confidence_score as a float (not
        None). Pre-fix, this exception escaped finalize via the outer
        except and returned ``{"execution_meta": {}}`` — gate symptom.
        """
        state = _base_state(
            [
                HumanMessage(content="What's in the KB?"),
                AIMessage(
                    content="",
                    tool_calls=[{"id": "1", "name": "x", "args": {}}],
                ),
                ToolMessage(content="result data", name="x", tool_call_id="1"),
                AIMessage(
                    content="The KB says stuff.",
                    usage_metadata={
                        "input_tokens": 10,
                        "output_tokens": 5,
                        "total_tokens": 15,
                    },
                ),
            ]
        )
        # Tool meta carries a plan_id so the loop body executes (the
        # bug only fires when record_plan is actually invoked, not
        # when the loop is skipped).
        state["tool_rounds"] = 1
        state["tool_output_metas"] = [
            {
                "tool_id": "powerpoint-deck",
                "status": "success",
                "result_count": 1,
                "is_empty": False,
                "has_errors": False,
                "latency_ms": 100,
                "max_relevance_score": 0.7,
                "plan_id": "plan-abc",
                "plan_summary": {"title": "X"},
                "plan_url": "/api/v1/skill-plans/plan-abc",
            }
        ]

        async def _boom(*args, **kwargs):
            raise RuntimeError("simulated record_plan failure")

        # Patch the bound name in cross_session_memory so the
        # finalize-level local import (``from ..cross_session_memory
        # import record_plan``) resolves to our exploding stub. Inject
        # a non-None store so the Track C block actually executes —
        # otherwise ``resolve_runtime_store`` returns None and the
        # whole if-guard is bypassed (test would pass for the wrong
        # reason).
        with patch(
            "retrieval_agent.graph.cross_session_memory.record_plan",
            side_effect=_boom,
        ):
            result = await finalize_node(
                state,
                config={"configurable": {"thread_id": "t1"}},
                store=_FakeStore(),
            )

        meta = result["execution_meta"]
        # Two bars: ExecutionMeta is populated (NOT the empty-dict
        # fallback from the outer except), AND confidence_score is a
        # real float — both are required for the acceptance gate.
        assert meta, "finalize returned empty execution_meta — outer except fired"
        assert meta.get("confidence") in {
            "high",
            "medium",
            "low",
            "unknown",
            "not_applicable",
        }
        assert isinstance(meta.get("confidence_score"), float)
        assert meta["confidence_score"] is not None

    @pytest.mark.asyncio
    async def test_lra_path_metas_without_plan_id_are_safe(self, attrs_patched):
        """LRA acceptance tests run SQL/graph tools whose metas have
        ``plan_id == ""`` — the loop body must skip without invoking
        record_plan. Belt-and-suspenders pin: even if record_plan would
        crash, an empty plan_id meta should never reach it.
        """
        state = _base_state(
            [
                HumanMessage(content="top roles 2025"),
                AIMessage(
                    content="",
                    tool_calls=[{"id": "1", "name": "emagine_sql_search", "args": {}}],
                ),
                ToolMessage(
                    content='[{"role": "x"}]',
                    name="emagine_sql_search",
                    tool_call_id="1",
                ),
                AIMessage(
                    content="Top roles are X.",
                    usage_metadata={
                        "input_tokens": 10,
                        "output_tokens": 5,
                        "total_tokens": 15,
                    },
                ),
            ]
        )
        state["tool_rounds"] = 1
        # The default ToolOutputMeta shape post-Track C: plan_id is "".
        state["tool_output_metas"] = [
            {
                "tool_id": "emagine_sql_search",
                "status": "success",
                "result_count": 1,
                "is_empty": False,
                "has_errors": False,
                "latency_ms": 100,
                "max_relevance_score": 0.8,
                "plan_id": "",
                "plan_summary": None,
                "plan_url": "",
            }
        ]

        async def _boom(*args, **kwargs):
            raise RuntimeError("must not be called for empty plan_id")

        with patch(
            "retrieval_agent.graph.cross_session_memory.record_plan",
            side_effect=_boom,
        ):
            result = await finalize_node(
                state,
                config={"configurable": {"thread_id": "t1"}},
                store=_FakeStore(),
            )

        meta = result["execution_meta"]
        assert meta
        assert isinstance(meta.get("confidence_score"), float)

    @pytest.mark.asyncio
    async def test_returned_execution_meta_is_not_a_tool_meta(self, attrs_patched):
        """Pin the variable-shadowing fix.

        The Track C regression named the loop variable ``meta`` (same
        as the outer ExecutionMeta), so after iterating
        ``tool_output_metas`` the outer ``meta`` was rebound to the
        last tool meta. The lane block then mutated the tool meta and
        the return statement shipped it as ``execution_meta`` — losing
        every standard field including ``confidence_score``. This test
        guards against that exact regression by asserting the returned
        execution_meta has the SHAPE of an ExecutionMeta (timing +
        confidence) and does NOT have the SHAPE of a tool meta
        (``tool_id`` / ``status`` / ``result_count``).
        """
        state = _base_state(
            [
                HumanMessage(content="top roles 2025"),
                AIMessage(
                    content="",
                    tool_calls=[{"id": "1", "name": "emagine_sql_search", "args": {}}],
                ),
                ToolMessage(
                    content='[{"role": "x"}]',
                    name="emagine_sql_search",
                    tool_call_id="1",
                ),
                AIMessage(
                    content="Top roles are X.",
                    usage_metadata={
                        "input_tokens": 10,
                        "output_tokens": 5,
                        "total_tokens": 15,
                    },
                ),
            ]
        )
        state["tool_rounds"] = 1
        state["tool_output_metas"] = [
            {
                "tool_id": "emagine_sql_search",
                "status": "success",
                "result_count": 1,
                "is_empty": False,
                "has_errors": False,
                "latency_ms": 100,
                "max_relevance_score": 0.8,
                "plan_id": "",
                "plan_summary": None,
                "plan_url": "",
            }
        ]

        result = await finalize_node(
            state,
            config={"configurable": {"thread_id": "t1"}},
            store=_FakeStore(),
        )
        meta = result["execution_meta"]

        # ExecutionMeta-shape positives: timing fields populated.
        assert "total_latency_ms" in meta
        assert "confidence" in meta
        assert "confidence_score" in meta
        assert isinstance(meta["confidence_score"], float)

        # tool-meta-shape negatives: must NOT contain these keys —
        # their presence proves variable shadowing rebound ``meta`` to
        # the tool meta dict.
        assert "tool_id" not in meta
        assert "result_count" not in meta
        assert "max_relevance_score" not in meta


# ---------------------------------------------------------------------------
# Per-turn execution_meta persisted on AI message additional_kwargs
#
# Without this, /threads/{id}/state only carries the LATEST turn's
# execution_meta in top-level state — earlier assistant messages on
# history reload have no latency / confidence / suggested_followups.
# The reducer replaces the existing AIMessage by id with a copy that
# merges ``lra_execution_meta`` / ``lra_suggested_followups`` /
# ``lra_run_id`` into ``additional_kwargs``.
# ---------------------------------------------------------------------------


class TestFinalizeAttachesPerTurnMetaToAiMessage:
    @pytest.mark.asyncio
    async def test_attaches_execution_meta_to_latest_ai_message(self, attrs_patched):
        ai = AIMessage(content="answer", id="a1")
        state = _base_state([HumanMessage(content="q"), ai])
        state["tool_rounds"] = 0

        result = await finalize_node(state, config={})

        # The reducer replaces by id — so we get back exactly one
        # AIMessage with the same id and merged additional_kwargs.
        msgs = result.get("messages", [])
        assert len(msgs) == 1
        updated = msgs[0]
        assert isinstance(updated, AIMessage)
        assert updated.id == "a1"
        assert updated.content == "answer"

        kwargs = updated.additional_kwargs or {}
        assert "lra_execution_meta" in kwargs
        assert isinstance(kwargs["lra_execution_meta"], dict)
        # Sanity-check a few canonical fields surface through.
        assert "confidence" in kwargs["lra_execution_meta"]
        assert "lra_suggested_followups" in kwargs
        assert isinstance(kwargs["lra_suggested_followups"], list)

    @pytest.mark.asyncio
    async def test_preserves_existing_additional_kwargs(self, attrs_patched):
        # Pre-existing kwargs (e.g. reasoning_content from Gemini) must
        # survive the merge — we only ADD ``lra_*`` keys.
        ai = AIMessage(
            content="answer",
            id="a1",
            additional_kwargs={"reasoning_content": "thinking..."},
        )
        state = _base_state([HumanMessage(content="q"), ai])

        result = await finalize_node(state, config={})

        msgs = result.get("messages", [])
        assert len(msgs) == 1
        kwargs = msgs[0].additional_kwargs or {}
        assert kwargs.get("reasoning_content") == "thinking..."
        assert "lra_execution_meta" in kwargs

    @pytest.mark.asyncio
    async def test_attaches_span_id_when_request_span_id_present(self, attrs_patched):
        ai = AIMessage(content="answer", id="a1")
        state = _base_state([HumanMessage(content="q"), ai])

        result = await finalize_node(
            state,
            config={"configurable": {"request_span_id": "trace-abc-123"}},
        )

        msgs = result.get("messages", [])
        kwargs = (msgs[0].additional_kwargs or {}) if msgs else {}
        # Persisted as ``lra_span_id`` (semantic correctness — it IS a
        # Phoenix span_id, not an AG-UI run_id). The feedback flow can
        # annotate the span directly without the run_id→span_id cache.
        assert kwargs.get("lra_span_id") == "trace-abc-123"

    @pytest.mark.asyncio
    async def test_uses_request_started_at_when_threaded(self, attrs_patched):
        # Turn-start time (captured at /copilot request entry by
        # copilot.py) wins over finalize-time so long-running skill
        # turns don't show up as if they completed "just now".
        ai = AIMessage(content="answer", id="a1")
        state = _base_state([HumanMessage(content="q"), ai])

        result = await finalize_node(
            state,
            config={
                "configurable": {
                    "request_started_at": "2026-01-15T10:30:00+00:00",
                }
            },
        )

        msgs = result.get("messages", [])
        kwargs = (msgs[0].additional_kwargs or {}) if msgs else {}
        assert kwargs.get("lra_created_at") == "2026-01-15T10:30:00+00:00"

    @pytest.mark.asyncio
    async def test_skips_when_no_ai_message_exists(self, attrs_patched):
        # Defensive — first turn before agent has emitted anything.
        # The empty-state branch of finalize_node returns the zero meta;
        # we just verify no crash and no spurious message update.
        state = _base_state([HumanMessage(content="q")])

        result = await finalize_node(state, config={})

        # The base finalize result still carries execution_meta /
        # suggested_followups, but no message replacement should fire.
        assert "messages" not in result or result.get("messages") == []

    @pytest.mark.asyncio
    async def test_attaches_created_at_iso_timestamp(self, attrs_patched):
        # Per-message ``lra_created_at`` lets the FE render realistic
        # timestamps on history reload instead of ``new Date()`` for
        # every message after a refresh.
        ai = AIMessage(content="answer", id="a1")
        state = _base_state([HumanMessage(content="q"), ai])

        result = await finalize_node(state, config={})

        msgs = result.get("messages", [])
        kwargs = (msgs[0].additional_kwargs or {}) if msgs else {}
        ts = kwargs.get("lra_created_at")
        assert isinstance(ts, str)
        # ISO 8601 (UTC) — parseable by datetime.fromisoformat.
        from datetime import datetime as _dt

        parsed = _dt.fromisoformat(ts)
        assert parsed.tzinfo is not None  # UTC offset present

    @pytest.mark.asyncio
    async def test_preserves_existing_created_at(self, attrs_patched):
        # Re-finalize on the same message (e.g. grounding-verifier
        # rerun) must NOT rewrite the original timestamp — the user's
        # perception of "when this turn happened" stays stable.
        existing_ts = "2026-01-01T00:00:00+00:00"
        ai = AIMessage(
            content="answer",
            id="a1",
            additional_kwargs={"lra_created_at": existing_ts},
        )
        state = _base_state([HumanMessage(content="q"), ai])

        result = await finalize_node(state, config={})

        msgs = result.get("messages", [])
        kwargs = (msgs[0].additional_kwargs or {}) if msgs else {}
        assert kwargs.get("lra_created_at") == existing_ts

    @pytest.mark.asyncio
    async def test_attaches_to_latest_ai_when_multiple(self, attrs_patched):
        # Multi-turn checkpoint state — only the LATEST AI message
        # should be updated; prior-turn messages stay untouched
        # (the reducer adds without affecting other ids).
        first_ai = AIMessage(content="first answer", id="a1")
        second_ai = AIMessage(content="second answer", id="a2")
        state = _base_state(
            [
                HumanMessage(content="q1"),
                first_ai,
                HumanMessage(content="q2"),
                second_ai,
            ]
        )

        result = await finalize_node(state, config={})

        msgs = result.get("messages", [])
        assert len(msgs) == 1
        # Only a2 (the latest) is in the update — a1 isn't touched.
        assert msgs[0].id == "a2"
        kwargs = msgs[0].additional_kwargs or {}
        assert "lra_execution_meta" in kwargs
