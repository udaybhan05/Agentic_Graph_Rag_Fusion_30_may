"""Spec 024 — agent prompt extension for iteration intent.

Pin tests for the helper that fetches per-skill prior plan records
from cross-session memory, and the formatter that turns them into a
``<prior_skill_plans>`` block injected into the agent system prompt.

These tests are the keystone of the FE iteration UX: without the
agent prompt knowing a prior plan exists, it never sets
``prior_plan_id`` on the tool args — every "Edit slide N" message
falls back to full re-generation (~30 s+) instead of routing through
the iteration endpoint (≤ 8 s p50). The plumbing for the dispatch
already shipped in Track C; this is the piece that makes it fire.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any
from unittest.mock import MagicMock

import pytest
from langchain_core.tools import BaseTool
from pydantic import BaseModel

from retrieval_agent.graph.cross_session_memory import SkillPlanRecord
from retrieval_agent.graph.nodes.agent import (
    _fetch_prior_skill_plans,
    _format_prior_plans_block,
)
from retrieval_agent.tools.registry.models import (
    RegisteredTool,
    ToolCategory,
    ToolMetadata,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@contextmanager
def _patch_timeout(agent_module, timeout_s: float):
    """Temporarily lower the helper's fan-out timeout for tests that
    need to exercise the wait_for branch without sleeping for the
    production budget."""
    original = agent_module._PRIOR_PLANS_FETCH_TIMEOUT_S
    agent_module._PRIOR_PLANS_FETCH_TIMEOUT_S = timeout_s
    try:
        yield
    finally:
        agent_module._PRIOR_PLANS_FETCH_TIMEOUT_S = original


class _NoopArgs(BaseModel):
    pass


def _make_tool(name: str) -> BaseTool:
    """Construct a minimal BaseTool stub. The helper only reads
    ``tool.name`` and the registry lookup, so we don't need a real
    runner."""
    tool = MagicMock(spec=BaseTool)
    tool.name = name
    return tool


def _registered(skill_id: str, *, category: ToolCategory) -> RegisteredTool:
    return RegisteredTool(
        tool=None,
        metadata=ToolMetadata(
            id=skill_id,
            display_name=skill_id,
            category=category,
            description="",
        ),
    )


class _StubRegistry:
    """Test double that satisfies the ``ToolRegistry`` protocol used
    by the helper (a single ``get(name) -> RegisteredTool | None``).
    """

    def __init__(self, entries: dict[str, RegisteredTool]) -> None:
        self._entries = entries

    def get(self, tool_id: str) -> RegisteredTool | None:
        return self._entries.get(tool_id)


class _InMemoryStore:
    """Minimal async store standing in for the LangGraph cross-session
    backend. Mirrors the shape used in test_cross_session_plan_record.py
    so `get_latest_plan` works end-to-end."""

    def __init__(self) -> None:
        self._data: dict[tuple, dict[str, Any]] = {}

    async def aput(self, namespace, key, value) -> None:
        self._data[(tuple(namespace), key)] = value

    async def aget(self, namespace, key):
        v = self._data.get((tuple(namespace), key))
        if v is None:
            return None
        return {"value": v}


async def _seed_plan(
    store: _InMemoryStore,
    *,
    thread_id: str,
    skill_id: str,
    plan_id: str = "plan-abc",
    title: str = "Q3 Sales Review",
    slide_count: int | None = 10,
    section_count: int | None = None,
    bullets: list[str] | None = None,
) -> None:
    """Write a SkillPlanRecord into the in-memory store so
    ``get_latest_plan`` returns it. Mirrors the production write path
    from finalize.record_plan. Async to share the running test event
    loop — wrapping ``run_until_complete`` here would deadlock because
    pytest-asyncio's loop is already running."""
    record = SkillPlanRecord(
        latest_plan_id=plan_id,
        summary={
            "title": title,
            "slide_count": slide_count,
            "section_count": section_count,
            "summary_bullets": bullets or ["a", "b", "c", "d"],
        },
    )
    # ``main`` mirrors the production ``_MEMORY_KEY`` constant in
    # cross_session_memory — keep them in sync (a constant rename
    # there would silently break this seed otherwise).
    namespace = ("plans", thread_id, skill_id)
    await store.aput(namespace, "main", record.model_dump())


# ---------------------------------------------------------------------------
# _fetch_prior_skill_plans
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestFetchPriorSkillPlans:
    async def test_returns_record_for_skill_with_plan(self) -> None:
        store = _InMemoryStore()
        await _seed_plan(store, thread_id="t1", skill_id="powerpoint-deck")
        registry = _StubRegistry(
            {
                "powerpoint-deck": _registered(
                    "powerpoint-deck", category=ToolCategory.THINKY_ACTIONS
                )
            }
        )

        plans = await _fetch_prior_skill_plans(
            store, "t1", [_make_tool("powerpoint-deck")], registry
        )

        assert "powerpoint-deck" in plans
        assert plans["powerpoint-deck"].latest_plan_id == "plan-abc"

    async def test_skips_non_thinky_skills(self) -> None:
        """Non-skill tools (retrieval / web / utility) must NOT be
        looked up — they don't have plan records and a stray fetch
        would just be wasted bytes."""
        store = _InMemoryStore()
        registry = _StubRegistry(
            {
                "emagine_sql_search": _registered(
                    "emagine_sql_search", category=ToolCategory.RETRIEVAL
                ),
                "tavily_search": _registered("tavily_search", category=ToolCategory.WEB_SEARCH),
                "request_clarification": _registered(
                    "request_clarification", category=ToolCategory.UTILITY
                ),
            }
        )

        plans = await _fetch_prior_skill_plans(
            store,
            "t1",
            [
                _make_tool("emagine_sql_search"),
                _make_tool("tavily_search"),
                _make_tool("request_clarification"),
            ],
            registry,
        )

        assert plans == {}

    async def test_omits_skills_without_a_plan(self) -> None:
        store = _InMemoryStore()
        # powerpoint-deck has a plan; html-presentation has nothing yet.
        await _seed_plan(store, thread_id="t1", skill_id="powerpoint-deck")
        registry = _StubRegistry(
            {
                "powerpoint-deck": _registered(
                    "powerpoint-deck", category=ToolCategory.THINKY_ACTIONS
                ),
                "html-presentation": _registered(
                    "html-presentation", category=ToolCategory.THINKY_ACTIONS
                ),
            }
        )

        plans = await _fetch_prior_skill_plans(
            store,
            "t1",
            [_make_tool("powerpoint-deck"), _make_tool("html-presentation")],
            registry,
        )

        assert "powerpoint-deck" in plans
        assert "html-presentation" not in plans

    async def test_returns_empty_when_store_is_none(self) -> None:
        registry = _StubRegistry(
            {
                "powerpoint-deck": _registered(
                    "powerpoint-deck", category=ToolCategory.THINKY_ACTIONS
                )
            }
        )
        plans = await _fetch_prior_skill_plans(
            None, "t1", [_make_tool("powerpoint-deck")], registry
        )
        assert plans == {}

    async def test_returns_empty_when_thread_id_blank(self) -> None:
        # A thread without an id (e.g. fresh session before checkpoint
        # writes) shouldn't issue lookups against a wildcard namespace.
        store = _InMemoryStore()
        registry = _StubRegistry(
            {
                "powerpoint-deck": _registered(
                    "powerpoint-deck", category=ToolCategory.THINKY_ACTIONS
                )
            }
        )
        plans = await _fetch_prior_skill_plans(store, "", [_make_tool("powerpoint-deck")], registry)
        assert plans == {}

    async def test_returns_empty_when_no_tools_bound(self) -> None:
        store = _InMemoryStore()
        registry = _StubRegistry({})
        assert await _fetch_prior_skill_plans(store, "t1", None, registry) == {}
        assert await _fetch_prior_skill_plans(store, "t1", [], registry) == {}

    async def test_no_store_traffic_when_no_skill_tools_present(self) -> None:
        """Build 95399 regression — for LRA turns that bind only
        retrieval / web / utility tools, ``_fetch_prior_skill_plans``
        MUST NOT touch the store at all. Pre-fix the helper iterated
        sequentially with ``await get_latest_plan`` per tool, even for
        non-skill tools — wait, no. The category filter was already in
        place, so ``get_latest_plan`` was never called for non-skill
        tools. The actual regression was different: see
        ``test_skill_lookups_run_in_parallel_under_load`` below.
        Verifies the short-circuit nonetheless."""
        store = _InMemoryStore()
        # Sentinel: monkey-patch the store's aget to record calls.
        calls: list[tuple] = []

        async def aget(*args, **kwargs):  # type: ignore[no-untyped-def]
            calls.append((args, kwargs))
            return None

        store.aget = aget  # type: ignore[assignment]

        registry = _StubRegistry(
            {
                "emagine_sql_search": _registered(
                    "emagine_sql_search", category=ToolCategory.RETRIEVAL
                ),
                "tavily_search": _registered("tavily_search", category=ToolCategory.WEB_SEARCH),
            }
        )

        plans = await _fetch_prior_skill_plans(
            store,
            "t1",
            [_make_tool("emagine_sql_search"), _make_tool("tavily_search")],
            registry,
        )

        assert plans == {}
        assert calls == [], (
            "store.aget MUST NOT be called when no thinky-actions skill "
            "tools are bound — every store round-trip stacks under "
            "parallel acceptance load (build 95399 root cause)."
        )

    async def test_skill_lookups_run_in_parallel(self) -> None:
        """Pin the parallel-fan-out fix that resolved build 95399's
        acceptance-latency regression.

        Pre-fix, the helper sequenced per-skill ``await
        get_latest_plan`` calls. With 3 visible thinky skills × 2-3
        agent rounds × 6 LRA cases running concurrently against the
        dev Postgres pool, sequential round-trips stacked into
        seconds of wall clock per turn. The fix uses ``asyncio.gather``
        — total wall clock should track the SLOWEST single lookup,
        not the sum.
        """
        import asyncio
        import time

        store = _InMemoryStore()

        # Each lookup blocks for 100ms. Sequential = 300ms; parallel ≈
        # 100ms. Test passes if the fan-out completes in < 200ms — gives
        # ample slack for CI variability while still proving the
        # parallelism.
        async def slow_aget(*args, **kwargs):  # type: ignore[no-untyped-def]
            await asyncio.sleep(0.1)
            return None

        store.aget = slow_aget  # type: ignore[assignment]

        registry = _StubRegistry(
            {
                sid: _registered(sid, category=ToolCategory.THINKY_ACTIONS)
                for sid in ("powerpoint-deck", "html-presentation", "html-landing-pages")
            }
        )
        tools = [_make_tool(sid) for sid in registry._entries]

        start = time.perf_counter()
        plans = await _fetch_prior_skill_plans(store, "t1", tools, registry)
        elapsed = time.perf_counter() - start

        assert plans == {}, "no records seeded — should be empty"
        assert elapsed < 0.2, (
            f"3 lookups in {elapsed:.3f}s — fan-out is sequential? "
            "Build 95399's regression: parallel-load latency stacks."
        )

    async def test_timeout_returns_empty_does_not_raise(self) -> None:
        """A degraded / hanging store must not block the agent turn.
        The helper wraps the gather in ``asyncio.wait_for`` with a
        bounded budget; on timeout it returns ``{}`` so the prompt
        block stays empty and the turn proceeds normally — iteration
        intent simply doesn't fire."""
        import asyncio

        store = _InMemoryStore()

        async def hanging_aget(*args, **kwargs):  # type: ignore[no-untyped-def]
            # Block far longer than the helper's timeout budget.
            await asyncio.sleep(60)
            return None

        store.aget = hanging_aget  # type: ignore[assignment]

        registry = _StubRegistry(
            {
                "powerpoint-deck": _registered(
                    "powerpoint-deck", category=ToolCategory.THINKY_ACTIONS
                ),
            }
        )

        # Patch the timeout to a tight budget so the test doesn't itself
        # take forever. 50ms is plenty for the gather to fire and
        # asyncio.wait_for to cancel.
        from retrieval_agent.graph.nodes import agent as agent_module

        with _patch_timeout(agent_module, 0.05):
            plans = await _fetch_prior_skill_plans(
                store, "t1", [_make_tool("powerpoint-deck")], registry
            )

        assert plans == {}


# ---------------------------------------------------------------------------
# _format_prior_plans_block
# ---------------------------------------------------------------------------


class TestFormatPriorPlansBlock:
    def test_empty_input_returns_empty_string(self) -> None:
        # No prior plans → no block. Critical so first-turn / fresh-skill
        # invocations don't pollute the cached prefix with an empty
        # tag and bust the prompt cache for nothing.
        assert _format_prior_plans_block({}) == ""

    def test_single_skill_renders_handle_and_summary(self) -> None:
        record = SkillPlanRecord(
            latest_plan_id="plan-abc",
            summary={
                "title": "Q3 Sales Review",
                "slide_count": 10,
                "section_count": None,
                "summary_bullets": ["Revenue", "Top accounts", "Risks", "Asks"],
            },
        )
        block = _format_prior_plans_block({"powerpoint-deck": record})

        assert "<prior_skill_plans>" in block
        assert "</prior_skill_plans>" in block
        assert "powerpoint-deck" in block
        # plan_id VALUE intentionally does NOT appear in the prompt —
        # the LLM is unreliable at transcribing UUIDs (production
        # caught a one-character flip that 404'd iteration). The
        # factory resolves the canonical plan_id from cross-session
        # memory. The trailing "do not mention plan_id" guidance line
        # legitimately uses the term ``plan_id`` as a meta-reference,
        # so we check for the actual value, not the word.
        assert "plan-abc" not in block
        assert "plan_id=plan-abc" not in block
        assert "Q3 Sales Review" in block
        assert "10 slides" in block
        # All four bullets should appear.
        for bullet in ("Revenue", "Top accounts", "Risks", "Asks"):
            assert bullet in block

    def test_section_count_used_for_landing_pages(self) -> None:
        # html-landing-pages reports section_count, not slide_count.
        # Scope the negative assertion to the per-skill HEADER line —
        # the iteration-guidance prose later in the block intentionally
        # mentions "slide/section by index" as part of the trigger
        # vocabulary.
        record = SkillPlanRecord(
            latest_plan_id="plan-xyz",
            summary={
                "title": "Marketing site",
                "slide_count": None,
                "section_count": 7,
                "summary_bullets": ["a", "b", "c", "d"],
            },
        )
        block = _format_prior_plans_block({"html-landing-pages": record})

        assert "7 sections" in block
        # The skill-header line contains the size_hint — must NOT say
        # "slide" since this skill counts sections.
        header_line = next(line for line in block.splitlines() if "html-landing-pages" in line)
        assert "slide" not in header_line.lower()

    def test_singular_slide_pluralisation(self) -> None:
        record = SkillPlanRecord(
            latest_plan_id="plan-1",
            summary={
                "title": "Pop quiz",
                "slide_count": 1,
                "section_count": None,
                "summary_bullets": ["a", "b", "c", "d"],
            },
        )
        assert "1 slide)" in _format_prior_plans_block({"powerpoint-deck": record})

    def test_iteration_guidance_present(self) -> None:
        # The block must teach the agent WHEN to set
        # ``iterate_on_prior=true``. After the trim (the verbose
        # iteration-endpoint paragraph moved into a structural
        # wrapper invariant), the prompt only needs the flag name +
        # iterate-vs-fresh distinction.
        record = SkillPlanRecord(
            latest_plan_id="x",
            summary={
                "title": "X",
                "slide_count": 5,
                "section_count": None,
                "summary_bullets": ["a", "b", "c", "d"],
            },
        )
        block = _format_prior_plans_block({"powerpoint-deck": record})
        assert "iterate_on_prior" in block
        # Iterate-vs-fresh distinction — the agent must recognise
        # NEW content and leave the flag false.
        assert "false" in block.lower() or "NEW" in block

    def test_block_does_not_leak_to_user_facing_answer(self) -> None:
        # Defends FR-022 spirit: internal classifier signals must not
        # show up in the final answer text. We pin the trust-boundary
        # sentence so a future trim doesn't drop it.
        record = SkillPlanRecord(
            latest_plan_id="x",
            summary={
                "title": "X",
                "slide_count": 5,
                "section_count": None,
                "summary_bullets": ["a", "b", "c", "d"],
            },
        )
        block = _format_prior_plans_block({"powerpoint-deck": record})
        # Trimmed wording — match the new "internal use" / "don't
        # mention" phrasing. The single sentence covers both the
        # trust-boundary signal AND the final-answer clause.
        assert "internal use" in block.lower()
        assert "don't mention" in block.lower() or "do not mention" in block.lower()

    def test_handles_missing_summary_fields_gracefully(self) -> None:
        # Empty / partial summary should not crash the formatter — a
        # plan can be created before its summary fully populates if a
        # writer races a malformed record into the store. Defensive:
        # render what we can and skip what we can't.
        record = SkillPlanRecord(
            latest_plan_id="plan-partial",
            summary={
                "title": "",
                "slide_count": None,
                "section_count": None,
                "summary_bullets": [],
            },
        )
        block = _format_prior_plans_block({"powerpoint-deck": record})
        assert "powerpoint-deck" in block
        # plan_id intentionally NOT exposed (see commentary on
        # ``test_single_skill_renders_handle_and_summary``).
        assert "plan-partial" not in block

    def test_multiple_skills_each_get_their_own_entry(self) -> None:
        ppt = SkillPlanRecord(
            latest_plan_id="ppt1",
            summary={
                "title": "Deck",
                "slide_count": 8,
                "section_count": None,
                "summary_bullets": ["a", "b", "c", "d"],
            },
        )
        html = SkillPlanRecord(
            latest_plan_id="html1",
            summary={
                "title": "Page",
                "slide_count": None,
                "section_count": 5,
                "summary_bullets": ["w", "x", "y", "z"],
            },
        )
        block = _format_prior_plans_block({"powerpoint-deck": ppt, "html-landing-pages": html})
        # plan_id intentionally NOT exposed for either skill.
        assert "ppt1" not in block
        assert "html1" not in block
        # Skill identifiers + size hints still surface so the agent
        # can pick the right tool.
        assert "powerpoint-deck" in block
        assert "html-landing-pages" in block
        assert "8 slides" in block
        assert "5 sections" in block

    def test_iteration_prompt_rule_forbids_expansion(self) -> None:
        # Production caught (correlation cdec6391) the agent expanding
        # a 70-char user request into 563 chars of invented specifics
        # ('bold typography', 'strong visual layout', 'impactful
        # language' — none of which the user asked for). The patcher
        # then refused because those imagined details weren't
        # schema-expressible. The block must explicitly forbid this.
        record = SkillPlanRecord(
            latest_plan_id="x",
            summary={
                "title": "X",
                "slide_count": 5,
                "section_count": None,
                "summary_bullets": ["a", "b", "c", "d"],
            },
        )
        block = _format_prior_plans_block({"powerpoint-deck": record})
        # Must mention "verbatim" — the canonical instruction.
        assert "VERBATIM" in block or "verbatim" in block.lower()
        # Must explicitly forbid invention of design / typography /
        # visual / layout details (the exact failure mode in prod).
        assert "do not expand" in block.lower() or "do not invent" in block.lower()
        assert "typography" in block.lower()
