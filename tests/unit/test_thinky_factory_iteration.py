"""Spec 024 T066 — Thinky-Actions tool dispatches to the right endpoint.

When the agent sets ``prior_plan_id`` in tool args, the factory routes
to ``client.skills_edit`` (Track B's iteration endpoint). Otherwise
the legacy ``client.execute_lra`` path runs unchanged.

Pin tests for the args-schema injection, the kwarg split, and the
dispatch branch — the LangGraph integration test (full agent run)
sits in tests/integration and isn't reproduced here.
"""

from __future__ import annotations

from typing import Any

import pytest

from retrieval_agent.core.thinky_actions_models import (
    ActionResult,
    ArtifactResponse,
    SkillDescriptor,
)
from retrieval_agent.core.types import success
from retrieval_agent.tools.definitions.thinky.factory import (
    _inject_prior_plan_id_field,
    _split_kwargs,
    build_skill_tool,
)

# ---------------------------------------------------------------------------
# Schema injection
# ---------------------------------------------------------------------------


class TestInjectPriorPlanIdField:
    """Tool args schema injection — replaces the legacy
    ``prior_plan_id: str`` UUID field with an ``iterate_on_prior:
    bool`` flag. The function name is preserved as a backward-compat
    alias for callers that haven't yet migrated; the test file keeps
    the old class name to avoid splintering test discovery."""

    def test_iterate_on_prior_field_added_to_prompt_fallback_schema(self):
        schema = {
            "type": "object",
            "properties": {"prompt": {"type": "string"}},
            "required": ["prompt"],
        }
        result = _inject_prior_plan_id_field(schema)
        assert "iterate_on_prior" in result["properties"]
        assert result["properties"]["iterate_on_prior"]["type"] == "boolean"
        assert result["properties"]["iterate_on_prior"]["default"] is False
        # NOT required — optional by design (most calls are fresh generation).
        assert "iterate_on_prior" not in result.get("required", [])
        # Original prompt field preserved.
        assert "prompt" in result["properties"]
        # Legacy UUID field is NOT injected — the LLM must never see
        # a UUID arg (transcription error class).
        assert "prior_plan_id" not in result["properties"]

    def test_idempotent_on_already_injected_schema(self):
        schema = {
            "type": "object",
            "properties": {
                "prompt": {"type": "string"},
                "iterate_on_prior": {
                    "type": "boolean",
                    "description": "existing",
                },
            },
            "required": ["prompt"],
        }
        result = _inject_prior_plan_id_field(schema)
        # Pre-existing description preserved (don't clobber).
        assert result["properties"]["iterate_on_prior"]["description"] == "existing"

    def test_schema_without_properties_passes_through(self):
        # Defensive: malformed schemas (no ``properties``) shouldn't crash.
        schema = {"type": "object"}
        assert _inject_prior_plan_id_field(schema) == schema


# ---------------------------------------------------------------------------
# Kwarg splitting
# ---------------------------------------------------------------------------


class TestSplitKwargs:
    """``_split_kwargs`` returns ``(prompt, content, iterate_on_prior, params)``.

    The third slot used to be ``prior_plan_id: str | None`` but the LLM
    is unreliable at transcribing UUIDs (production caught a one-char
    flip that 404'd iteration). The slot is now a boolean — the
    canonical plan_id is resolved by the wrapper from cross-session
    memory."""

    def test_iterate_on_prior_extracted(self):
        prompt, content, iterate_on_prior, params = _split_kwargs(
            {
                "prompt": "change slide 2 title",
                "content": None,
                "iterate_on_prior": True,
                "extra": "params-go-here",
            }
        )
        assert prompt == "change slide 2 title"
        assert content is None
        assert iterate_on_prior is True
        assert params == {"extra": "params-go-here"}

    def test_iterate_on_prior_absent_defaults_false(self):
        _, _, iterate_on_prior, params = _split_kwargs({"prompt": "x"})
        assert iterate_on_prior is False
        assert params == {}

    def test_legacy_prior_plan_id_treated_as_iteration_intent(self):
        # Older agent builds (or cached prompts) may still emit
        # ``prior_plan_id``. The wrapper IGNORES the value but treats
        # the field's presence as ``iterate_on_prior=true``.
        _, _, iterate_on_prior, params = _split_kwargs({"prompt": "x", "prior_plan_id": "p-old"})
        assert iterate_on_prior is True
        # The legacy value is consumed (popped) — it MUST NOT leak
        # into params where the wrapper would otherwise propagate it
        # to thinky-actions.
        assert "prior_plan_id" not in params

    def test_explicit_iterate_false_overrides_nothing(self):
        _, _, iterate_on_prior, _ = _split_kwargs({"prompt": "x", "iterate_on_prior": False})
        assert iterate_on_prior is False


# ---------------------------------------------------------------------------
# Dispatch branching — execute_lra vs skills_edit
# ---------------------------------------------------------------------------


def _skill_descriptor() -> SkillDescriptor:
    return SkillDescriptor(
        id="powerpoint-deck",
        display_name="PowerPoint Deck",
        short_description="Test skill",
        slash_command="/create-deck",
        category="content",
        visibility="public",
        expected_latency_ms=120000,
        idempotent=False,
        parameters={"type": "object", "properties": {}, "required": []},
    )


def _success_action_result(plan_id: str | None = None) -> ActionResult:
    return ActionResult(
        status="success",
        artifact=ArtifactResponse(
            primary_name="deck.pptx",
            primary_path="deck.pptx",
            primary_url="/artifacts/x/deck.pptx",
            content_type=(
                "application/vnd.openxmlformats-officedocument.presentationml.presentation"
            ),
            size_bytes=1024,
            plan_id=plan_id,
            plan_summary=(
                {"title": "X", "summary_bullets": ["a", "b", "c", "d"]} if plan_id else None
            ),
            plan_url=f"/api/v1/skill-plans/{plan_id}" if plan_id else None,
        ),
        latency_ms=5000,
        action_run_id="conv-1",
    )


class _StubClient:
    def __init__(self) -> None:
        self.execute_lra_calls: list[dict] = []
        self.skills_edit_calls: list[dict] = []

    async def execute_lra(self, **kwargs: Any):
        self.execute_lra_calls.append(kwargs)
        return success(_success_action_result(plan_id=None))

    async def skills_edit(self, **kwargs: Any):
        self.skills_edit_calls.append(kwargs)
        return success(_success_action_result(plan_id="new-plan-id"))


@pytest.mark.asyncio
class TestDispatchBranching:
    async def test_no_prior_plan_id_calls_execute_lra(self, monkeypatch):
        client = _StubClient()
        # Stub LangChain config + user_id ContextVars used by _execute.
        monkeypatch.setattr(
            "retrieval_agent.tools.definitions.thinky.factory.ensure_config",
            lambda: {"configurable": {"thread_id": "conv-1"}},
        )
        monkeypatch.setattr(
            "retrieval_agent.tools.definitions.thinky.factory.get_current_user_id",
            lambda: "user-1",
        )
        # Structural invariant — fresh dispatch requires the slash
        # flag. Simulate the slash turn the slash_dispatch_node sets
        # in production.
        monkeypatch.setattr(
            "retrieval_agent.tools.definitions.thinky.factory.get_was_skill_dispatch",
            lambda: True,
        )
        tool, _ = build_skill_tool(
            skill=_skill_descriptor(),
            client=client,  # type: ignore[arg-type]
            artifact_url_prefix="/artifacts",
        )
        result_str = await tool.ainvoke({"prompt": "make me a deck"})
        assert client.execute_lra_calls
        assert not client.skills_edit_calls
        assert "deck.pptx" in result_str

    async def test_iterate_on_prior_routes_to_skills_edit_with_canonical_plan_id(self, monkeypatch):
        # Iteration intent + canonical plan_id from cross-session
        # memory → /skills/edit. The LLM never transcribes the UUID;
        # the wrapper resolves it from memory (production caught a
        # one-char flip that 404'd the iteration endpoint).
        client = _StubClient()
        monkeypatch.setattr(
            "retrieval_agent.tools.definitions.thinky.factory.ensure_config",
            lambda: {"configurable": {"thread_id": "conv-42"}},
        )
        monkeypatch.setattr(
            "retrieval_agent.tools.definitions.thinky.factory.get_current_user_id",
            lambda: "user-1",
        )

        # Stub cross-session memory to return a canonical record.
        async def _fake_get_latest_plan(store, *, thread_id, skill_id):
            from unittest.mock import MagicMock

            record = MagicMock()
            record.latest_plan_id = "plan-canonical"
            return record

        from unittest.mock import MagicMock

        monkeypatch.setattr(
            "retrieval_agent.graph.cross_session_memory.get_latest_plan",
            _fake_get_latest_plan,
        )
        monkeypatch.setattr(
            "retrieval_agent.graph.cross_session_memory.resolve_runtime_store",
            lambda config, injected: MagicMock(),
        )

        tool, _ = build_skill_tool(
            skill=_skill_descriptor(),
            client=client,  # type: ignore[arg-type]
            artifact_url_prefix="/artifacts",
        )
        await tool.ainvoke(
            {
                "prompt": "change slide 2 title to Q3 Highlights",
                "iterate_on_prior": True,
            }
        )
        assert not client.execute_lra_calls
        assert len(client.skills_edit_calls) == 1
        call = client.skills_edit_calls[0]
        # Canonical plan_id from memory is what hits thinky-actions.
        assert call["prior_plan_id"] == "plan-canonical"
        assert call["change_request"] == "change slide 2 title to Q3 Highlights"
        assert call["conversation_id"] == "conv-42"
        assert call["user_id"] == "user-1"

    async def test_iteration_with_blank_prompt_returns_missing_change_error(self, monkeypatch):
        client = _StubClient()
        monkeypatch.setattr(
            "retrieval_agent.tools.definitions.thinky.factory.ensure_config",
            lambda: {"configurable": {"thread_id": "conv-1"}},
        )
        monkeypatch.setattr(
            "retrieval_agent.tools.definitions.thinky.factory.get_current_user_id",
            lambda: "user-1",
        )
        tool, _ = build_skill_tool(
            skill=_skill_descriptor(),
            client=client,  # type: ignore[arg-type]
            artifact_url_prefix="/artifacts",
        )
        result_str = await tool.ainvoke({"prompt": "", "iterate_on_prior": True})
        # Iteration MUST carry a change description; no LLM call is made.
        assert not client.execute_lra_calls
        assert not client.skills_edit_calls
        assert "missing_change_request" in result_str
