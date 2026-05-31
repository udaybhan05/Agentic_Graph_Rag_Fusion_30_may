"""Unit tests for finalize node span attribute emission (Spec 017)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage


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
    }
    base.update(overrides)
    return base


@pytest.fixture
def mock_env(monkeypatch):
    from retrieval_agent.core.config import JudgeConfig

    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.get_graph_config",
        lambda: MagicMock(max_tool_iterations=5),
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
        lambda: MagicMock(get=lambda _: None, list_ids=lambda: []),
    )
    # Parallel judge OFF — these tests isolate the non-judge codepath
    # (envelope parse / deterministic synthesis) so the ``confidence_source``
    # assertions aren't overridden by a judge verdict.
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.get_judge_config",
        lambda: JudgeConfig(enabled=False),
    )


@pytest.mark.asyncio
async def test_tool_error_count_zero_with_no_errors(mock_env, monkeypatch) -> None:
    captured_attrs: dict = {}

    def capture_attrs(node_name, **kwargs):
        captured_attrs.update(kwargs)

    monkeypatch.setattr("retrieval_agent.graph.nodes.finalize.add_node_attributes", capture_attrs)

    from retrieval_agent.graph.nodes.finalize import finalize_node

    state = _make_state(
        messages=[
            HumanMessage(content="hello"),
            AIMessage(content="hi"),
            ToolMessage(content="result", tool_call_id="tc1"),
        ]
    )
    await finalize_node(state, MagicMock(get=lambda *a, **kw: {}))
    assert captured_attrs.get("execution.tool_error_count") == 0


@pytest.mark.asyncio
async def test_tool_error_count_with_error_messages(mock_env, monkeypatch) -> None:
    captured_attrs: dict = {}

    def capture_attrs(node_name, **kwargs):
        captured_attrs.update(kwargs)

    monkeypatch.setattr("retrieval_agent.graph.nodes.finalize.add_node_attributes", capture_attrs)

    from retrieval_agent.graph.nodes.finalize import finalize_node

    err_msg1 = ToolMessage(content="fail", tool_call_id="tc1")
    err_msg1.status = "error"  # type: ignore[attr-defined]
    err_msg2 = ToolMessage(content="fail2", tool_call_id="tc2")
    err_msg2.status = "error"  # type: ignore[attr-defined]
    ok_msg = ToolMessage(content="ok", tool_call_id="tc3")

    state = _make_state(messages=[err_msg1, err_msg2, ok_msg])
    await finalize_node(state, MagicMock(get=lambda *a, **kw: {}))
    assert captured_attrs.get("execution.tool_error_count") == 2


@pytest.mark.asyncio
async def test_confidence_and_grounding_attrs_emitted(mock_env, monkeypatch) -> None:
    """Envelope-present path: when an <agent_metadata> tag is present in
    the final AIMessage (the self-report block restored in 018 §5.4),
    its confidence / grounding values flow through
    ``_compute_confidence_fields`` into Phoenix as ``execution.confidence``
    / ``execution.grounding``.

    With the judge disabled, finalize cannot override the envelope, so
    ``confidence_source`` tags the span as ``"envelope"`` — distinct
    from ``"deterministic"`` (synthetic fallback based on tool rounds /
    source count) and ``"judge"`` (LLM judge verdict). This lets
    dashboards separate agent self-report from pipeline heuristics.

    The removed ``agent_metadata.*`` debug attributes (dropped in the
    lean simplification) MUST stay gone.
    """
    captured_attrs: dict = {}

    def capture_attrs(node_name, **kwargs):
        captured_attrs.update(kwargs)

    monkeypatch.setattr("retrieval_agent.graph.nodes.finalize.add_node_attributes", capture_attrs)

    from retrieval_agent.graph.nodes.finalize import finalize_node

    answer = (
        "A [1].\n\n<agent_metadata>"
        "<confidence>high</confidence>"
        "<grounding>fully_grounded</grounding>"
        "<reasoning>cited</reasoning>"
        "</agent_metadata>"
    )
    state = _make_state(
        messages=[
            HumanMessage(content="q"),
            AIMessage(content=answer),
        ],
        tool_rounds=1,
    )
    await finalize_node(state, MagicMock(get=lambda *a, **kw: {}))
    assert captured_attrs.get("execution.confidence") == "high"
    assert captured_attrs.get("execution.grounding") == "fully_grounded"
    assert captured_attrs.get("execution.confidence_source") == "envelope"
    # Legacy agent_metadata.* attributes are intentionally no longer emitted.
    assert "agent_metadata.present" not in captured_attrs
    assert "agent_metadata.malformed" not in captured_attrs


@pytest.mark.asyncio
async def test_missing_metadata_tag_does_not_emit_legacy_attrs(mock_env, monkeypatch) -> None:
    """Plain answer (no <agent_metadata> tag, judge disabled, zero tool
    rounds) → deterministic fallback. Confirm the deprecated
    ``agent_metadata.*`` span attributes are NOT present.
    """
    captured_attrs: dict = {}

    def capture_attrs(node_name, **kwargs):
        captured_attrs.update(kwargs)

    monkeypatch.setattr("retrieval_agent.graph.nodes.finalize.add_node_attributes", capture_attrs)

    from retrieval_agent.graph.nodes.finalize import finalize_node

    state = _make_state(
        messages=[
            HumanMessage(content="q"),
            AIMessage(content="A plain answer."),
        ]
    )
    await finalize_node(state, MagicMock(get=lambda *a, **kw: {}))
    assert "agent_metadata.present" not in captured_attrs
    assert "agent_metadata.malformed" not in captured_attrs


@pytest.mark.asyncio
async def test_model_override_used_in_model_id(mock_env, monkeypatch) -> None:
    captured_attrs: dict = {}

    def capture_attrs(node_name, **kwargs):
        captured_attrs.update(kwargs)

    monkeypatch.setattr("retrieval_agent.graph.nodes.finalize.add_node_attributes", capture_attrs)

    from retrieval_agent.graph.nodes.finalize import finalize_node

    override = "vertex_ai/gemini-2.5-pro"
    config_mock = MagicMock()
    config_mock.get = lambda key, default=None: (
        {"model_override": override} if key == "configurable" else default
    )

    state = _make_state()
    await finalize_node(state, config_mock)
    assert captured_attrs.get("config.model_id") == override


@pytest.mark.asyncio
async def test_agent_model_reported_for_substantive_turn(monkeypatch) -> None:
    """Substantive turns report the task-specific ``agent_model``."""
    from retrieval_agent.core.config import JudgeConfig

    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.get_graph_config",
        lambda: MagicMock(max_tool_iterations=5),
    )
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.get_generation_config",
        lambda: MagicMock(
            model="vertex_ai/gemini-2.5-flash",
            agent_model="vertex_ai/claude-sonnet-4-6",
            direct_response_model="vertex_ai/claude-haiku-4-5",
            temperature=0.0,
        ),
    )
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.get_tool_registry",
        lambda: MagicMock(get=lambda _: None, list_ids=lambda: []),
    )
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.get_judge_config",
        lambda: JudgeConfig(enabled=False),
    )

    captured_attrs: dict = {}
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.add_node_attributes",
        lambda _node, **kwargs: captured_attrs.update(kwargs),
    )

    from retrieval_agent.graph.nodes.finalize import finalize_node

    state = _make_state(gate_classification="substantive", tool_rounds=2)
    await finalize_node(state, MagicMock(get=lambda *a, **kw: {}))
    assert captured_attrs["config.model_id"] == "vertex_ai/claude-sonnet-4-6"


@pytest.mark.asyncio
async def test_direct_response_model_reported_for_conversational_turn(
    monkeypatch,
) -> None:
    """Conversational turns report the ``direct_response_model`` that ran."""
    from retrieval_agent.core.config import JudgeConfig

    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.get_graph_config",
        lambda: MagicMock(max_tool_iterations=5),
    )
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.get_generation_config",
        lambda: MagicMock(
            model="vertex_ai/gemini-2.5-flash",
            agent_model="vertex_ai/claude-sonnet-4-6",
            direct_response_model="vertex_ai/claude-haiku-4-5",
            temperature=0.0,
        ),
    )
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.get_tool_registry",
        lambda: MagicMock(get=lambda _: None, list_ids=lambda: []),
    )
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.get_judge_config",
        lambda: JudgeConfig(enabled=False),
    )

    captured_attrs: dict = {}
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.add_node_attributes",
        lambda _node, **kwargs: captured_attrs.update(kwargs),
    )

    from retrieval_agent.graph.nodes.finalize import finalize_node

    state = _make_state(gate_classification="conversational", tool_rounds=0)
    await finalize_node(state, MagicMock(get=lambda *a, **kw: {}))
    assert captured_attrs["config.model_id"] == "vertex_ai/claude-haiku-4-5"


@pytest.mark.asyncio
async def test_document_fallback_reported_when_flag_set(monkeypatch) -> None:
    """When ``_model_fallback_reason`` is present in state, finalize reports
    the fallback model as effective and the configured one separately, so
    the FE can render the swap (e.g. Claude → Gemini for a PDF turn)."""
    from retrieval_agent.core.config import JudgeConfig

    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.get_graph_config",
        lambda: MagicMock(max_tool_iterations=5),
    )
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.get_generation_config",
        lambda: MagicMock(
            model="vertex_ai/gemini-2.5-flash",
            agent_model="vertex_ai/claude-sonnet-4-6",
            direct_response_model="vertex_ai/claude-haiku-4-5",
            document_fallback_model="vertex_ai/gemini-2.5-flash",
            temperature=0.0,
        ),
    )
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.get_tool_registry",
        lambda: MagicMock(get=lambda _: None, list_ids=lambda: []),
    )
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.get_judge_config",
        lambda: JudgeConfig(enabled=False),
    )

    captured_attrs: dict = {}
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.add_node_attributes",
        lambda _node, **kwargs: captured_attrs.update(kwargs),
    )

    from retrieval_agent.graph.nodes.finalize import finalize_node

    state = _make_state(
        gate_classification="substantive",
        tool_rounds=0,
        _model_fallback_reason="document_attachment",
    )
    result = await finalize_node(state, MagicMock(get=lambda *a, **kw: {}))

    # Phoenix span attrs: effective model is the fallback, configured is what
    # the user asked for, and the fallback reason is surfaced.
    assert captured_attrs["config.model_id"] == "vertex_ai/gemini-2.5-flash"
    assert captured_attrs["config.configured_model_id"] == "vertex_ai/claude-sonnet-4-6"
    assert captured_attrs["config.model_fallback_reason"] == "document_attachment"

    # FE-facing ExecutionMeta mirrors the same three fields.
    meta = result["execution_meta"]
    assert meta["model_id"] == "vertex_ai/gemini-2.5-flash"
    assert meta["configured_model_id"] == "vertex_ai/claude-sonnet-4-6"
    assert meta["model_fallback_reason"] == "document_attachment"


@pytest.mark.asyncio
async def test_document_fallback_absent_when_flag_not_set(monkeypatch) -> None:
    """With no ``_model_fallback_reason`` in state, finalize reports the
    configured model only and leaves the fallback-reason field empty — the
    FE should not render any swap notice."""
    from retrieval_agent.core.config import JudgeConfig

    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.get_graph_config",
        lambda: MagicMock(max_tool_iterations=5),
    )
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.get_generation_config",
        lambda: MagicMock(
            model="vertex_ai/gemini-2.5-flash",
            agent_model="vertex_ai/claude-sonnet-4-6",
            direct_response_model="vertex_ai/claude-haiku-4-5",
            document_fallback_model="vertex_ai/gemini-2.5-flash",
            temperature=0.0,
        ),
    )
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.get_tool_registry",
        lambda: MagicMock(get=lambda _: None, list_ids=lambda: []),
    )
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.get_judge_config",
        lambda: JudgeConfig(enabled=False),
    )

    captured_attrs: dict = {}
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.finalize.add_node_attributes",
        lambda _node, **kwargs: captured_attrs.update(kwargs),
    )

    from retrieval_agent.graph.nodes.finalize import finalize_node

    state = _make_state(gate_classification="substantive", tool_rounds=2)
    result = await finalize_node(state, MagicMock(get=lambda *a, **kw: {}))

    assert captured_attrs["config.model_id"] == "vertex_ai/claude-sonnet-4-6"
    assert captured_attrs["config.configured_model_id"] == "vertex_ai/claude-sonnet-4-6"
    assert captured_attrs["config.model_fallback_reason"] == ""

    meta = result["execution_meta"]
    assert meta["model_id"] == "vertex_ai/claude-sonnet-4-6"
    assert meta["configured_model_id"] == "vertex_ai/claude-sonnet-4-6"
    assert meta.get("model_fallback_reason", "") == ""
