"""Unit tests for the Thinky Actions tool factory."""

from __future__ import annotations

import json

import pytest

from retrieval_agent.core.thinky_actions_client import (
    ThinkyActionsError,
)
from retrieval_agent.core.thinky_actions_models import (
    ActionResult,
    ArtifactResponse,
    SkillDescriptor,
)
from retrieval_agent.core.types import failure, success
from retrieval_agent.tools.definitions.thinky.factory import (
    _compute_budget_ms,
    _rewrite_artifact_path,
    _serialise_action_result,
    build_skill_tool,
    sync_registry_with_catalog,
)
from retrieval_agent.tools.registry.models import ToolCategory
from retrieval_agent.tools.registry.registry import ToolRegistry


class _FakeClient:
    """Stand-in for ``ThinkyActionsClient.execute_lra``.

    Records the last invocation so tests can assert on the body and the
    derived ``budget_ms``. Returns ``next_result`` on demand.
    """

    def __init__(self, next_result) -> None:
        self.next_result = next_result
        self.last_call: dict | None = None

    async def execute_lra(self, **kwargs) -> object:
        self.last_call = dict(kwargs)
        return self.next_result


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _skill(
    *,
    skill_id: str = "html-presentation",
    slash: str | None = "/create-html",
    latency_ms: int = 15_000,
) -> SkillDescriptor:
    return SkillDescriptor(
        id=skill_id,
        display_name="HTML Presentation",
        short_description="Create a single-file HTML deck.",
        slash_command=slash,
        expected_latency_ms=latency_ms,
    )


# ---------------------------------------------------------------------------
# Artifact URL rewriting
# ---------------------------------------------------------------------------


def test_rewrite_strips_artifacts_and_prepends_configured_prefix() -> None:
    rewritten, ok = _rewrite_artifact_path(
        "/artifacts/cid_abc/report.pptx", "/api/thinky-artifacts"
    )
    assert rewritten == "/api/thinky-artifacts/cid_abc/report.pptx"
    assert ok is True


def test_rewrite_flags_malformed_upstream_for_downstream_rejection() -> None:
    """Unexpected upstream URL shape signals ``ok=False`` so the caller
    can replace the artifact block with a structured failure rather
    than forwarding an untrusted URL to the FE.
    """
    _, absolute_ok = _rewrite_artifact_path("https://cdn/foo.pdf", "/api/x")
    _, empty_ok = _rewrite_artifact_path("", "/api/x")
    _, other_prefix_ok = _rewrite_artifact_path("/download/abc", "/api/x")
    assert absolute_ok is False
    assert empty_ok is False
    assert other_prefix_ok is False


def test_serialise_rewrites_artifact_url_and_preserves_envelope() -> None:
    action = ActionResult(
        status="success",
        artifact=ArtifactResponse(
            name="deck.pptx",
            path="/artifacts/cid_xyz/deck.pptx",
            content_type="application/octet-stream",
            size_bytes=1024,
        ),
        display={"template": "keynote"},
        latency_ms=4321,
        action_run_id="cid_xyz",
    )
    payload = json.loads(
        _serialise_action_result(
            action,
            artifact_prefix="/api/thinky-artifacts",
            skill_id="html-presentation",
        )
    )
    assert payload["status"] == "success"
    assert payload["skill"] == "html-presentation"
    assert payload["source"] == "thinky_actions"
    assert payload["artifact"]["url"] == "/api/thinky-artifacts/cid_xyz/deck.pptx"
    assert payload["display"] == {"template": "keynote"}
    assert "error" not in payload
    # Missing ``usage`` stays absent (skills that ran pre-cost-tracking keep
    # working) — finalize's aggregator treats absent as $0 contribution.
    assert "usage" not in payload


def test_serialise_propagates_plan_handles_to_agent_payload() -> None:
    """Spec 024 contract: when the upstream artifact carries plan handles
    (planner+renderer skills), the JSON the agent sees MUST include
    ``plan_id`` / ``plan_summary`` / ``plan_url`` on the artifact.

    Without this propagation:
    * The agent has nothing to copy when the user requests an iteration,
      so it hallucinates a short string (observed: a 12-char prefix of
      the conversation_id) and the iteration endpoint rejects it 422.
    * ``tool_node._extract_plan_handles_from_thinky_result`` reads
      ``artifact.plan_id`` from this exact JSON; an empty value drops
      the meta off ``tool_output_metas``.
    * ``finalize_node`` then has nothing to record into cross-session
      memory, so subsequent turns' ``<prior_skill_plans>`` block stays
      empty — the regression hides on retrieval-only conversations and
      surfaces only when the user finally asks for an edit.
    """
    plan_summary = {
        "title": "About emagine",
        "slide_count": 9,
        "section_count": None,
        "summary_bullets": [
            "Title slide — brand tagline and positioning",
            "Who we are — founding story and footprint",
            "Key numbers — revenue, consultants, days delivered",
            "Closing CTA — contact and brand sign-off",
        ],
    }
    action = ActionResult(
        status="success",
        artifact=ArtifactResponse(
            name="deck.pptx",
            path="/artifacts/cid_xyz/deck.pptx",
            content_type=(
                "application/vnd.openxmlformats-officedocument.presentationml.presentation"
            ),
            size_bytes=235_000,
            plan_id="03b4189040cb42f7894c357ffc46f005",
            plan_summary=plan_summary,
            plan_url="/api/v1/skill-plans/03b4189040cb42f7894c357ffc46f005",
        ),
        latency_ms=64_035,
        action_run_id="cid_xyz",
    )
    payload = json.loads(
        _serialise_action_result(
            action,
            artifact_prefix="/api/thinky-artifacts",
            skill_id="powerpoint-deck",
        )
    )
    artifact = payload["artifact"]
    assert artifact["plan_id"] == "03b4189040cb42f7894c357ffc46f005"
    assert artifact["plan_summary"] == plan_summary
    assert artifact["plan_url"] == "/api/v1/skill-plans/03b4189040cb42f7894c357ffc46f005"


def test_serialise_omits_plan_handles_when_absent_legacy_skills_unaffected() -> None:
    """Legacy ``mode: llm_loop`` skills leave plan handles ``None`` on
    the artifact response. Their JSON envelope must NOT include the
    keys at all (an explicit ``"plan_id": null`` would still trip
    ``tool_node`` heuristics that key off truthiness)."""
    action = ActionResult(
        status="success",
        artifact=ArtifactResponse(
            name="report.html",
            path="/artifacts/cid/report.html",
            content_type="text/html",
            size_bytes=12_345,
        ),
        latency_ms=21_000,
        action_run_id="cid",
    )
    payload = json.loads(
        _serialise_action_result(
            action,
            artifact_prefix="/api/thinky-artifacts",
            skill_id="html-presentation",
        )
    )
    artifact = payload["artifact"]
    assert "plan_id" not in artifact
    assert "plan_summary" not in artifact
    assert "plan_url" not in artifact


def test_serialise_embeds_usage_when_present_so_finalize_can_aggregate() -> None:
    """End-to-end contract: Thinky Actions emits ``ActionResult.usage`` →
    serialiser passes it through in the JSON envelope → finalize parses it
    back out. Without this pass-through the cost chain breaks silently.
    """
    from retrieval_agent.core.thinky_actions_models import UsageBreakdown

    action = ActionResult(
        status="success",
        artifact=ArtifactResponse(
            name="deck.pptx",
            path="/artifacts/cid_xyz/deck.pptx",
            content_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
            size_bytes=241_000,
        ),
        latency_ms=225_700,
        action_run_id="cid_xyz",
        usage=UsageBreakdown(
            input_tokens=8_200,
            output_tokens=1_400,
            cache_creation_tokens=5_000,
            cache_read_tokens=2_500,
            input_cost_usd=0.021,
            output_cost_usd=0.0145,
            total_cost_usd=0.0355,
            iterations=3,
            model="anthropic/claude-sonnet-4-6",
            fallback_used=False,
        ),
    )
    payload = json.loads(
        _serialise_action_result(
            action,
            artifact_prefix="/api/thinky-artifacts",
            skill_id="powerpoint-deck",
        )
    )
    assert "usage" in payload
    assert payload["usage"]["total_cost_usd"] == 0.0355
    assert payload["usage"]["iterations"] == 3
    assert payload["usage"]["model"] == "anthropic/claude-sonnet-4-6"
    assert payload["usage"]["input_tokens"] == 8_200
    assert payload["usage"]["cache_read_tokens"] == 2_500
    # source marker stays so finalize's fast-path substring check still matches.
    assert payload["source"] == "thinky_actions"


# ---------------------------------------------------------------------------
# Multi-file artifact shape
# ---------------------------------------------------------------------------


def test_action_result_parses_multi_file_shape_with_null_path() -> None:
    """Multi-file runs return ``path=None`` / ``url=None``; nullable legacy aliases must accept it."""
    from retrieval_agent.core.thinky_actions_models import ArtifactFile

    payload = {
        "status": "success",
        "artifact": {
            "primary_name": None,
            "primary_path": None,
            "primary_url": None,
            "zip_url": "/artifacts/cid_multi/deck_bundle.zip",
            "files": [
                {
                    "path": "emagine_news.pptx",
                    "basename": "emagine_news.pptx",
                    "size_bytes": 42_000,
                    "content_type": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                },
                {
                    "path": "assets/cover.png",
                    "basename": "cover.png",
                    "size_bytes": 128_000,
                    "content_type": "image/png",
                },
            ],
            "folder": "20260424T094947379_cid_multi_powerpoint-deck_deck",
            "name": None,
            "path": None,
            "url": None,
            "content_type": None,
            "size_bytes": None,
        },
        "latency_ms": 225_700,
        "action_run_id": "cid_multi",
    }
    parsed = ActionResult.model_validate(payload)
    assert parsed.artifact is not None
    assert parsed.artifact.path is None
    assert parsed.artifact.url is None
    assert parsed.artifact.primary_url is None
    assert parsed.artifact.zip_url == "/artifacts/cid_multi/deck_bundle.zip"
    assert len(parsed.artifact.files) == 2
    assert all(isinstance(f, ArtifactFile) for f in parsed.artifact.files)
    assert parsed.artifact.files[0].basename == "emagine_news.pptx"


def test_pick_artifact_url_prefers_primary_url_over_fallbacks() -> None:
    """``primary_url`` is the canonical single-file download URL on the
    new shape; it must win over every deprecated alias so we don't
    inadvertently forward a stale / wrong URL to the FE.
    """
    from retrieval_agent.tools.definitions.thinky.factory import _pick_artifact_url

    artifact = ArtifactResponse(
        primary_url="/artifacts/cid_p/report.html",
        zip_url="/artifacts/cid_p/report.zip",
        url="/artifacts/cid_p/legacy.html",
        path="/artifacts/cid_p/legacy.html",
        name="report.html",
    )
    assert _pick_artifact_url(artifact) == "/artifacts/cid_p/report.html"


def test_pick_artifact_url_falls_back_to_zip_url_for_multi_file() -> None:
    """Multi-file runs have no ``primary_url`` — the picker falls
    through to ``zip_url`` so the agent still surfaces a downloadable
    bundle instead of treating the artifact as URL-less.
    """
    from retrieval_agent.tools.definitions.thinky.factory import _pick_artifact_url

    artifact = ArtifactResponse(
        primary_url=None,
        zip_url="/artifacts/cid_multi/deck_bundle.zip",
        path=None,
        url=None,
    )
    assert _pick_artifact_url(artifact) == "/artifacts/cid_multi/deck_bundle.zip"


def test_pick_artifact_url_falls_back_to_legacy_path_when_only_alias_present() -> None:
    """Backward-compat guard: servers still on the pre-reshape release
    only populate the deprecated ``path`` alias. The picker must accept
    that so existing single-file skills keep working through the
    migration window.
    """
    from retrieval_agent.tools.definitions.thinky.factory import _pick_artifact_url

    artifact = ArtifactResponse(
        primary_url=None,
        zip_url=None,
        url=None,
        path="/artifacts/cid_legacy/out.pptx",
        name="out.pptx",
    )
    assert _pick_artifact_url(artifact) == "/artifacts/cid_legacy/out.pptx"


def test_pick_artifact_url_returns_none_when_every_url_field_empty() -> None:
    """An artifact with no URL anywhere is unusual (placeholder run) but
    must not crash the picker; the caller downgrades the response to a
    structured failure via the ``malformed_upstream_artifact`` envelope.
    """
    from retrieval_agent.tools.definitions.thinky.factory import _pick_artifact_url

    artifact = ArtifactResponse(
        primary_url=None,
        zip_url=None,
        path=None,
        url=None,
        name=None,
    )
    assert _pick_artifact_url(artifact) is None


def test_serialise_emits_zip_url_on_multi_file_run_with_primary() -> None:
    """When a run produced both a primary file AND a zip bundle, the
    agent payload surfaces BOTH — ``url`` points at the primary for
    one-click download, and ``zip_url`` is there so the agent can tell
    the user the full bundle is available.
    """
    action = ActionResult(
        status="success",
        artifact=ArtifactResponse(
            primary_name="report.html",
            primary_url="/artifacts/cid_mix/report.html",
            zip_url="/artifacts/cid_mix/report_bundle.zip",
            content_type="text/html",
            size_bytes=24_000,
        ),
        latency_ms=1500,
        action_run_id="cid_mix",
    )
    payload = json.loads(
        _serialise_action_result(
            action,
            artifact_prefix="/api/thinky-artifacts",
            skill_id="html-presentation",
        )
    )
    assert payload["status"] == "success"
    assert payload["artifact"]["url"] == "/api/thinky-artifacts/cid_mix/report.html"
    assert payload["artifact"]["zip_url"] == "/api/thinky-artifacts/cid_mix/report_bundle.zip"
    assert payload["artifact"]["name"] == "report.html"


def test_serialise_uses_zip_url_as_primary_for_pure_multi_file_run() -> None:
    """Pure multi-file runs (no primary file, only a bundle): the
    picker falls through to ``zip_url`` and the serialiser rewrites it
    in-place — ``zip_url`` does NOT also appear as a separate field
    because the ``url`` already IS the zip.
    """
    action = ActionResult(
        status="success",
        artifact=ArtifactResponse(
            primary_name=None,
            primary_url=None,
            zip_url="/artifacts/cid_multi/deck_bundle.zip",
            path=None,
            url=None,
            folder="20260424T094947379_cid_multi_powerpoint-deck_deck",
        ),
        latency_ms=195_400,
        action_run_id="cid_multi",
    )
    payload = json.loads(
        _serialise_action_result(
            action,
            artifact_prefix="/api/thinky-artifacts",
            skill_id="powerpoint-deck",
        )
    )
    assert payload["status"] == "success"
    assert payload["artifact"]["url"] == "/api/thinky-artifacts/cid_multi/deck_bundle.zip"
    # No separate ``zip_url`` key — the primary IS the zip, so the agent
    # only needs one download link.
    assert "zip_url" not in payload["artifact"]


def test_serialise_downgrades_to_failure_when_every_url_field_empty() -> None:
    """An artifact with no downloadable URL anywhere is an error. The
    serialiser swaps the envelope to a structured failure with
    ``malformed_upstream_artifact`` so the agent tells the user the
    skill output was unusable instead of rendering an empty success.
    """
    action = ActionResult(
        status="success",
        artifact=ArtifactResponse(
            primary_url=None,
            zip_url=None,
            path=None,
            url=None,
            name=None,
        ),
        latency_ms=50,
        action_run_id="cid_empty",
    )
    payload = json.loads(
        _serialise_action_result(
            action,
            artifact_prefix="/api/thinky-artifacts",
            skill_id="html-presentation",
        )
    )
    assert payload["status"] == "failure"
    assert payload["error"]["code"] == "malformed_upstream_artifact"
    assert "artifact" not in payload


# ---------------------------------------------------------------------------
# Budget propagation
# ---------------------------------------------------------------------------


def test_compute_budget_uses_skill_default_when_node_budget_unset() -> None:
    # Default is ``expected_latency_ms * 2`` — the server-recommended
    # multiplier. ``20_000 * 2 = 40_000``.
    assert _compute_budget_ms(20_000, None) == 40_000


def test_compute_budget_caps_at_upstream_hard_limit() -> None:
    # Source the cap from the module so future bumps keep these assertions honest.
    from retrieval_agent.tools.definitions.thinky.factory import _BUDGET_HARD_CAP_MS

    # Any expected_latency_ms whose × 2 exceeds the cap clamps to the cap.
    assert _compute_budget_ms(_BUDGET_HARD_CAP_MS, None) == _BUDGET_HARD_CAP_MS
    assert _compute_budget_ms(_BUDGET_HARD_CAP_MS * 10, None) == _BUDGET_HARD_CAP_MS


def test_compute_budget_prefers_node_override() -> None:
    from retrieval_agent.tools.definitions.thinky.factory import _BUDGET_HARD_CAP_MS

    assert _compute_budget_ms(10_000, 5_000) == 5_000
    # Node override above the cap is still clamped to the cap.
    assert _compute_budget_ms(10_000, _BUDGET_HARD_CAP_MS * 10) == _BUDGET_HARD_CAP_MS


# ---------------------------------------------------------------------------
# Tool execution (_execute closure)
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _simulate_slash_dispatch(monkeypatch):
    """Auto-set ``was_skill_dispatch=True`` for the fresh-dispatch
    tests below. The structural wrapper invariant refuses fresh
    dispatch on non-slash turns; in production, ``slash_dispatch_node``
    flips the flag, but these tests bypass the graph and call the
    tool directly. Tests that want to verify the refusal path can
    override with ``monkeypatch.setattr(... lambda: False)``."""
    monkeypatch.setattr(
        "retrieval_agent.tools.definitions.thinky.factory.get_was_skill_dispatch",
        lambda: True,
    )


async def test_tool_success_emits_json_envelope_with_rewritten_url() -> None:
    fake = _FakeClient(
        next_result=success(
            ActionResult(
                status="success",
                artifact=ArtifactResponse(
                    name="out.pptx",
                    path="/artifacts/cid_1/out.pptx",
                    content_type="application/octet-stream",
                    size_bytes=42,
                ),
                latency_ms=1200,
                action_run_id="cid_1",
            )
        )
    )
    tool, _ = build_skill_tool(
        skill=_skill(),
        client=fake,  # type: ignore[arg-type]
        artifact_url_prefix="/api/thinky-artifacts",
    )

    raw = await tool.ainvoke(
        {"prompt": "make a deck"},
        config={
            "configurable": {"thread_id": "cid_1"},
            "metadata": {"langgraph_node": "tools"},
        },
    )

    payload = json.loads(raw)
    assert payload["status"] == "success"
    assert payload["artifact"]["url"] == "/api/thinky-artifacts/cid_1/out.pptx"
    # ``prompt`` is peeled off kwargs and sent as the top-level field.
    assert fake.last_call is not None
    assert fake.last_call["prompt"] == "make a deck"
    # conversation_id mirrors LangGraph thread_id so artifacts scope correctly.
    assert fake.last_call["conversation_id"] == "cid_1"
    # Default budget for a 15 s expected-latency skill — ``15_000 * 2``.
    assert fake.last_call["budget_ms"] == 30_000


async def test_tool_rejects_malformed_artifact_url_upstream() -> None:
    """Upstream https:// URL → structured failure so arbitrary origins never reach the FE."""
    fake = _FakeClient(
        next_result=success(
            ActionResult(
                status="success",
                artifact=ArtifactResponse(
                    name="out.pptx",
                    path="https://evil.example/out.pptx",
                    content_type="application/octet-stream",
                    size_bytes=42,
                ),
                latency_ms=100,
                action_run_id="cid_evil",
            )
        )
    )
    tool, _ = build_skill_tool(
        skill=_skill(),
        client=fake,  # type: ignore[arg-type]
        artifact_url_prefix="/api/thinky-artifacts",
    )

    raw = await tool.ainvoke(
        {"prompt": "make a deck"},
        config={"configurable": {"thread_id": "cid_evil"}},
    )
    payload = json.loads(raw)
    assert payload["status"] == "failure"
    assert "artifact" not in payload
    assert payload["error"]["code"] == "malformed_upstream_artifact"


async def test_tool_missing_brief_returns_structured_failure_without_call() -> None:
    """Empty prompt short-circuits before any HTTP — no /execute_lra
    call is made, and the agent sees a structured ``missing_brief``
    envelope (US2 Acceptance #3).
    """
    fake = _FakeClient(
        next_result=success(ActionResult(status="success", action_run_id="cid_x", latency_ms=1))
    )
    tool, _ = build_skill_tool(
        skill=_skill(),
        client=fake,  # type: ignore[arg-type]
        artifact_url_prefix="/api/thinky-artifacts",
    )

    raw = await tool.ainvoke(
        {"prompt": "   "},
        config={"configurable": {"thread_id": "cid_x"}},
    )
    payload = json.loads(raw)
    assert payload["status"] == "failure"
    assert payload["error"]["code"] == "missing_brief"
    assert fake.last_call is None, "empty prompt must not reach Thinky Actions"


async def test_tool_failure_returns_structured_envelope_no_raise() -> None:
    fake = _FakeClient(
        next_result=failure(
            ThinkyActionsError(
                code="http_404",
                message="skill not found",
                status_code=404,
            )
        )
    )
    tool, _ = build_skill_tool(
        skill=_skill(),
        client=fake,  # type: ignore[arg-type]
        artifact_url_prefix="/api/thinky-artifacts",
    )

    raw = await tool.ainvoke(
        {"prompt": "x"},
        config={"configurable": {"thread_id": "cid_err"}},
    )

    payload = json.loads(raw)
    assert payload["status"] == "failure"
    assert payload["error"]["code"] == "http_404"
    assert payload["error"]["status_code"] == 404
    assert payload["source"] == "thinky_actions"
    # 4xx pass through verbatim — the upstream detail is useful.
    assert payload["error"]["message"] == "skill not found"


async def test_tool_timeout_returns_friendly_message_for_agent_narration() -> None:
    """Timeout errors return a user-facing actionable message so agent narration stays grounded."""
    for error_code in ("http_504", "timeout"):
        fake = _FakeClient(
            next_result=failure(
                ThinkyActionsError(
                    code=error_code,
                    message=f"Thinky Actions timed out: httpx.ReadTimeout [{error_code}]",
                    status_code=504 if error_code == "http_504" else None,
                )
            )
        )
        tool, _ = build_skill_tool(
            skill=_skill(),
            client=fake,  # type: ignore[arg-type]
            artifact_url_prefix="/api/thinky-artifacts",
        )

        raw = await tool.ainvoke(
            {"prompt": "x"},
            config={"configurable": {"thread_id": "cid_timeout"}},
        )

        payload = json.loads(raw)
        assert payload["status"] == "failure"
        assert payload["error"]["code"] == error_code
        # Friendly message replaces the raw upstream string — must
        # reference the skill name and mention narrowing scope so the
        # agent's paraphrase stays actionable.
        msg = payload["error"]["message"]
        assert "latency budget" in msg
        assert "narrow" in msg.lower() or "narrowing" in msg.lower()
        # Raw upstream message MUST NOT leak into the agent-facing field
        # (it would tempt the agent to paraphrase the traceback text).
        assert "httpx.ReadTimeout" not in msg


def test_args_schema_hoists_prompt_field_when_skill_declares_none() -> None:
    """Synthesize a required ``prompt`` field when the upstream schema is empty.

    Without it the LLM lands on ``args={}``, the missing_brief guard fires, and no
    /execute_lra call ever happens for skills that ship without explicit parameters.
    """
    from retrieval_agent.tools.definitions.thinky.factory import (
        _args_schema_with_prompt_fallback,
    )

    empty = {"type": "object", "properties": {}, "required": []}
    hoisted = _args_schema_with_prompt_fallback(empty)
    assert "prompt" in hoisted["properties"]
    assert hoisted["required"] == ["prompt"]
    assert hoisted["properties"]["prompt"]["type"] == "string"

    # None / missing — still hoists defaults.
    assert "prompt" in _args_schema_with_prompt_fallback(None)["properties"]

    # Schema that already declares real params passes through untouched.
    real = {
        "type": "object",
        "properties": {"template": {"type": "string"}},
        "required": ["template"],
    }
    assert _args_schema_with_prompt_fallback(real) == real


def test_args_schema_preserves_non_properties_json_schema_constructs() -> None:
    """Regression guard (PR review medium #1): the fallback must only
    fire on the known empty default — clobbering ``$ref`` /
    composition / pattern-properties schemas silently changes the tool
    contract the catalog advertised and breaks server-side validation
    for any skill whose schema evolves beyond flat ``properties``.
    """
    from retrieval_agent.tools.definitions.thinky.factory import (
        _args_schema_with_prompt_fallback,
    )

    ref_schema = {"$ref": "#/$defs/DeckParams", "$defs": {"DeckParams": {"type": "object"}}}
    assert _args_schema_with_prompt_fallback(ref_schema) == ref_schema

    one_of_schema = {
        "oneOf": [
            {"type": "object", "properties": {"template": {"type": "string"}}},
            {"type": "object", "properties": {"url": {"type": "string"}}},
        ]
    }
    assert _args_schema_with_prompt_fallback(one_of_schema) == one_of_schema

    all_of_schema = {
        "allOf": [
            {"type": "object", "properties": {"a": {"type": "string"}}},
            {"type": "object", "properties": {"b": {"type": "integer"}}},
        ]
    }
    assert _args_schema_with_prompt_fallback(all_of_schema) == all_of_schema

    pattern_schema = {
        "type": "object",
        "patternProperties": {"^field_[a-z]+$": {"type": "string"}},
    }
    assert _args_schema_with_prompt_fallback(pattern_schema) == pattern_schema

    additional_schema = {
        "type": "object",
        "properties": {},
        "required": [],
        "additionalProperties": {"type": "string"},
    }
    # Empty ``properties`` but a live ``additionalProperties`` constraint
    # — the schema is NOT the known empty default; must pass through.
    assert _args_schema_with_prompt_fallback(additional_schema) == additional_schema


def test_args_schema_handles_empty_default_variants() -> None:
    """The known empty default may arrive with cosmetic ``title`` or
    ``description`` keys and should still be hoisted; a genuinely empty
    dict ``{}`` hoists too (ambiguous but historically the server's
    'no schema' indicator).
    """
    from retrieval_agent.tools.definitions.thinky.factory import (
        _args_schema_with_prompt_fallback,
    )

    with_cosmetic = {
        "type": "object",
        "properties": {},
        "required": [],
        "title": "Empty skill params",
        "description": "No fields yet.",
    }
    hoisted = _args_schema_with_prompt_fallback(with_cosmetic)
    assert hoisted["required"] == ["prompt"]

    # Missing ``required`` array also counts as empty default.
    missing_required = {"type": "object", "properties": {}}
    assert _args_schema_with_prompt_fallback(missing_required)["required"] == ["prompt"]

    # Completely empty dict — server's 'no schema' indicator.
    assert _args_schema_with_prompt_fallback({})["required"] == ["prompt"]


def test_trim_inflight_drops_partial_multi_tool_call_batch() -> None:
    """Addresses reviewer finding: trailing-tail heuristics miss partial
    multi-tool-call batches.

    Scenario: a parallel fan-out ``AIMessage[a, b]`` where only tool
    result for ``a`` arrived in the state snapshot (``ToolMessage[a]``
    present, ``ToolMessage[b]`` missing). The previous backward-walk
    implementation treated the trailing ``ToolMessage`` as "closed" and
    passed the invalid sequence upstream, which Anthropic / OpenAI
    reject with a 400. A forward scan that validates every
    ``AIMessage.tool_calls`` batch against the set of resolved
    ``tool_call_id`` values catches this case.
    """
    from langchain_core.messages import AIMessage as _AIMsg
    from langchain_core.messages import HumanMessage, ToolMessage

    from retrieval_agent.tools.definitions.thinky.factory import (
        _trim_trailing_inflight,
    )

    messages = [
        HumanMessage(content="how's Q4 engagement + what's the DK split?"),
        _AIMsg(
            content="",
            tool_calls=[
                {"id": "call_a", "name": "t1", "args": {}, "type": "tool_call"},
                {"id": "call_b", "name": "t2", "args": {}, "type": "tool_call"},
            ],
        ),
        ToolMessage(content='{"ok": true}', tool_call_id="call_a", name="t1"),
        # call_b's ToolMessage is missing — partial resolution.
    ]

    trimmed = _trim_trailing_inflight(messages)

    # The entire partial batch (AIMessage + partial ToolMessage) is
    # dropped; only the user turn remains, and it's then popped as the
    # trailing HumanMessage.
    assert trimmed == []


def test_trim_inflight_preserves_closed_batch_before_inflight_tail() -> None:
    """Regression guard: a well-formed earlier batch must survive when a
    LATER AIMessage is in-flight. Forward scan finds the first
    invalid batch and truncates from there; anything cleanly resolved
    before it stays.
    """
    from langchain_core.messages import AIMessage as _AIMsg
    from langchain_core.messages import HumanMessage, ToolMessage

    from retrieval_agent.tools.definitions.thinky.factory import (
        _trim_trailing_inflight,
    )

    messages = [
        HumanMessage(content="earlier Q"),
        _AIMsg(
            content="",
            tool_calls=[{"id": "call_a", "name": "t1", "args": {}, "type": "tool_call"}],
        ),
        ToolMessage(content='{"ok": true}', tool_call_id="call_a", name="t1"),
        _AIMsg(content="cleanly answered"),
        HumanMessage(content="/slash dispatched"),
        _AIMsg(
            content="",
            tool_calls=[{"id": "slash_X", "name": "skill", "args": {}, "type": "tool_call"}],
        ),
    ]

    trimmed = _trim_trailing_inflight(messages)

    # The pre-existing closed round [Human, AI[a], Tool[a], AI] is
    # preserved; the trailing HumanMessage + forged AIMessage are both
    # removed (the HumanMessage is dropped as the current user turn).
    assert [type(m).__name__ for m in trimmed] == [
        "HumanMessage",
        "AIMessage",
        "ToolMessage",
        "AIMessage",
    ]
    assert trimmed[-1].content == "cleanly answered"


async def test_tool_drops_inflight_tool_call_from_conversation_history() -> None:
    """Regression guard: slash_dispatch forges an AIMessage with an
    unresolved tool_call and tool_node_fn stashes the state BEFORE the
    ToolNode runs — so the history snapshot ends with a dangling
    tool_call. Forwarding that upstream triggers a 400 from
    Anthropic/OpenAI (``tool_calls must be followed by tool messages``).
    The factory MUST trim the unresolved trailing call before sending
    ``conversation_history``.

    This exact defect was caught in live scenario 2 simulation
    against the local Thinky Actions container — keep the test so the
    trimming heuristic can't regress silently.
    """
    from langchain_core.messages import AIMessage as _AIMsg
    from langchain_core.messages import HumanMessage

    from retrieval_agent.context.request_context import set_current_turn_messages

    history = [
        HumanMessage(content="earlier question about Q4"),
        _AIMsg(content="Here's the answer: ..."),
        HumanMessage(content="/create-landing-page summarise that"),
        # Dangling forged tool_call — no matching ToolMessage downstream.
        _AIMsg(
            content="",
            tool_calls=[
                {
                    "id": "slash_dispatch_123",
                    "name": "html-landing-pages",
                    "args": {"prompt": "summarise that"},
                    "type": "tool_call",
                }
            ],
        ),
    ]
    set_current_turn_messages(history)
    try:
        fake = _FakeClient(
            next_result=success(
                ActionResult(status="success", action_run_id="cid_trim", latency_ms=1)
            )
        )
        tool, _ = build_skill_tool(
            skill=_skill(),
            client=fake,  # type: ignore[arg-type]
            artifact_url_prefix="/api/thinky-artifacts",
        )
        await tool.ainvoke(
            {"prompt": "summarise that"},
            config={"configurable": {"thread_id": "cid_trim"}},
        )
        assert fake.last_call is not None
        ch = fake.last_call["conversation_history"]
        assert ch is not None
        # Every assistant message in the forwarded history either has
        # NO tool_calls or every tool_call has a matching tool result.
        for m in ch:
            if m.get("role") == "assistant" and m.get("tool_calls"):
                pending = {tc["id"] for tc in m["tool_calls"]}
                resolved = {n.get("tool_call_id") for n in ch if n.get("role") == "tool"}
                assert pending.issubset(resolved), (
                    f"dangling tool_call leaked into conversation_history: {pending - resolved}"
                )
    finally:
        set_current_turn_messages(None)


async def test_tool_forwards_conversation_history_from_context_var() -> None:
    """FR-008: distilled in-turn messages flow into conversation_history.

    ``tool_node_fn`` stashes the current message stack on a ContextVar so
    tools that need multi-turn context (Thinky Actions skills) can read
    it without plumbing a new kwarg through the StructuredTool surface.
    Without this test it's easy to regress back to sending an empty
    payload to Thinky Actions — the biggest multi-turn quality hit.
    """
    from langchain_core.messages import AIMessage as _AIMsg
    from langchain_core.messages import HumanMessage

    from retrieval_agent.context.request_context import set_current_turn_messages

    history = [
        HumanMessage(content="hello"),
        _AIMsg(content="hi, how can I help?"),
        HumanMessage(content="summarise our Q4 attrition drivers"),
    ]
    set_current_turn_messages(history)
    try:
        fake = _FakeClient(
            next_result=success(
                ActionResult(status="success", action_run_id="cid_hist", latency_ms=1)
            )
        )
        tool, _ = build_skill_tool(
            skill=_skill(),
            client=fake,  # type: ignore[arg-type]
            artifact_url_prefix="/api/thinky-artifacts",
        )

        await tool.ainvoke(
            {"prompt": "turn that into a deck"},
            config={"configurable": {"thread_id": "cid_hist"}},
        )

        assert fake.last_call is not None
        ch = fake.last_call["conversation_history"]
        assert ch is not None
        # OpenAI-dict shape: list of {"role": ..., "content": ...} dicts.
        assert all(isinstance(m, dict) and "role" in m for m in ch)
        roles = [m["role"] for m in ch]
        # Trailing HumanMessage is dropped — the skill already receives
        # the current user turn verbatim via ``prompt``. Forwarding it
        # again in history would prompt the upstream model to respond
        # to the same question twice. See ``_trim_trailing_inflight``.
        assert roles == ["user", "assistant"]
    finally:
        set_current_turn_messages(None)


async def test_tool_builds_retrieval_context_from_recent_tool_messages() -> None:
    """When config doesn't pre-populate retrieval_context, derive it from
    ToolMessages on the in-turn stack and reshape AKB numbered-block
    output into ``{sources: [{source, snippet, score, ...}]}``. Skills
    consume ``sources`` directly — keeping the raw tool output shape
    forces the upstream LLM to re-do LRA's parsing at generation time
    and burns tokens on noise.
    """
    from langchain_core.messages import AIMessage as _AIMsg
    from langchain_core.messages import HumanMessage, ToolMessage

    from retrieval_agent.context.request_context import set_current_turn_messages

    vector_payload = (
        "[1] ID: doc_42 Score: 0.8712 Source: weaviate DataSource: emagine "
        "DocumentTitle: Q4 Engagement Survey Findings\n"
        "Engagement held flat quarter-over-quarter with a 4pp dip in DK.\n\n"
        "[2] ID: doc_43 Score: 0.6512 Source: weaviate DataSource: emagine\n"
        "Attrition drivers cluster around scope creep and stale career ladders."
    )

    history = [
        HumanMessage(content="what did Q4 surveys find?"),
        _AIMsg(
            content="",
            tool_calls=[{"id": "call_1", "name": "emagine_vector_search", "args": {"query": "Q4"}}],
        ),
        ToolMessage(
            content=vector_payload,
            tool_call_id="call_1",
            name="emagine_vector_search",
        ),
        _AIMsg(content="Here are the findings..."),
        HumanMessage(content="turn that into a deck"),
    ]
    set_current_turn_messages(history)
    try:
        fake = _FakeClient(
            next_result=success(
                ActionResult(status="success", action_run_id="cid_rc", latency_ms=1)
            )
        )
        tool, _ = build_skill_tool(
            skill=_skill(),
            client=fake,  # type: ignore[arg-type]
            artifact_url_prefix="/api/thinky-artifacts",
        )

        await tool.ainvoke(
            {"prompt": "make a 3-slide deck"},
            config={"configurable": {"thread_id": "cid_rc"}},
        )
        assert fake.last_call is not None
        rc = fake.last_call["retrieval_context"]
        assert isinstance(rc, dict)
        # New shape: {"sources": [...]}. No {"tool_results": ...} anymore.
        assert "tool_results" not in rc
        assert set(rc.keys()) <= {"summary", "sources"}
        sources = rc["sources"]
        assert len(sources) == 2
        first, second = sources
        assert first["source"] == "vector"
        assert first["doc_id"] == "doc_42"
        assert first["score"] == pytest.approx(0.8712)
        assert first["title"] == "Q4 Engagement Survey Findings"
        assert "Engagement held flat" in first["snippet"]
        assert second["source"] == "vector"
        assert second["doc_id"] == "doc_43"
        assert "title" not in second  # not present on the raw header
    finally:
        set_current_turn_messages(None)


async def test_tool_conversation_history_strips_lra_tool_traces() -> None:
    """Integration guard for the sanitizer: a state carrying LRA tool
    traces (``emagine_sql_search`` / ``emagine_vector_search`` tool_use
    + tool_result pairs) must emerge from the wrapper as plain
    user/assistant text, and the retrieval payload must land on
    ``retrieval_context.sources`` instead. This is the exact shape that
    unblocks Thinky Actions from the ``skill_budget_exceeded`` 504s
    seen in dev at ``22:10:20 UTC`` on ``thinky-actions-57c874545``.
    """
    from langchain_core.messages import AIMessage as _AIMsg
    from langchain_core.messages import HumanMessage, ToolMessage

    from retrieval_agent.context.request_context import set_current_turn_messages

    sql_payload = (
        "SQL Query: SELECT country, avg(rate) ...\n"
        "Resolution: template\n"
        "Confidence: 0.94\n"
        "Row Count: 2\n"
        "\n"
        "Results:\n"
        "| country | avg_rate |\n"
        "|---------|----------|\n"
        "| NL      | 620      |\n"
        "| DE      | 585      |"
    )
    vector_payload = (
        "[1] ID: doc_42 Score: 0.9100 Source: weaviate DataSource: emagine "
        "DocumentTitle: Rate Taxonomy Migration\n"
        "FE engineer rates rose 4% YoY across the EU pool."
    )

    history = [
        HumanMessage(content="rates for FE engineers in EU"),
        _AIMsg(
            content="",
            tool_calls=[
                {
                    "id": "call_sql",
                    "name": "emagine_sql_search",
                    "args": {"query": "rates for FE engineers in EU"},
                    "type": "tool_call",
                },
                {
                    "id": "call_vec",
                    "name": "emagine_vector_search",
                    "args": {"query": "FE engineer rates EU"},
                    "type": "tool_call",
                },
            ],
        ),
        ToolMessage(
            content=sql_payload,
            tool_call_id="call_sql",
            name="emagine_sql_search",
        ),
        ToolMessage(
            content=vector_payload,
            tool_call_id="call_vec",
            name="emagine_vector_search",
        ),
        _AIMsg(content="NL sits at ~620, DE ~585; taxonomy migration note confirms a 4% YoY lift."),
        HumanMessage(content="/create-landing-page summarise that as a rates landing page"),
    ]
    set_current_turn_messages(history)
    try:
        fake = _FakeClient(
            next_result=success(
                ActionResult(status="success", action_run_id="cid_clean", latency_ms=1)
            )
        )
        tool, _ = build_skill_tool(
            skill=_skill(),
            client=fake,  # type: ignore[arg-type]
            artifact_url_prefix="/api/thinky-artifacts",
        )

        await tool.ainvoke(
            {"prompt": "summarise that as a rates landing page"},
            config={"configurable": {"thread_id": "cid_clean"}},
        )

        assert fake.last_call is not None
        ch = fake.last_call["conversation_history"]
        assert ch is not None, "conversation_history must be forwarded"

        # No tool-role messages, no tool_calls, no tool_use/tool_result
        # blocks anywhere in the forwarded history. This is the contract
        # with Thinky Actions — any violation brings back the 504s.
        for msg in ch:
            assert msg["role"] in {"user", "assistant", "system"}, (
                f"unexpected role in forwarded history: {msg['role']!r}"
            )
            assert "tool_calls" not in msg, "tool_calls leaked into history"
            content = msg["content"]
            assert isinstance(content, str), (
                f"list-shaped content leaked (role={msg['role']}): {content!r}"
            )
            lowered = content.lower()
            assert "tool_use" not in lowered
            assert "tool_result" not in lowered
            # LRA-specific tool names must not survive as text — the
            # sanitizer drops the turns that carried them.
            assert "emagine_sql_search" not in content
            assert "emagine_vector_search" not in content

        # The original user text survives intact — that's the whole
        # point of preserving history at all.
        user_turns = [m["content"] for m in ch if m["role"] == "user"]
        assert "rates for FE engineers in EU" in user_turns
        # Assistant narrative that never referenced a tool by name is
        # preserved too.
        assistant_turns = [m["content"] for m in ch if m["role"] == "assistant"]
        assert any("NL sits at ~620" in text for text in assistant_turns)

        # Retrieval data rides on ``retrieval_context.sources``, not on
        # history — three entries (2 SQL row-table falls back to one
        # entry, 1 vector block splits into its own entry).
        rc = fake.last_call["retrieval_context"]
        assert isinstance(rc, dict)
        source_tags = [s["source"] for s in rc["sources"]]
        assert "sql" in source_tags
        assert "vector" in source_tags
    finally:
        set_current_turn_messages(None)


# ---------------------------------------------------------------------------
# _sanitize_history_for_thinky (unit)
# ---------------------------------------------------------------------------


def test_sanitize_drops_tool_role_messages() -> None:
    """OpenAI-shape tool-result turns (``role="tool"``) must not survive
    into the forwarded history — Thinky Actions exposes a different
    tool list so referencing historical LRA tool_call_ids confuses the
    upstream model.
    """
    from retrieval_agent.tools.definitions.thinky.factory import (
        _sanitize_history_for_thinky,
    )

    cleaned = _sanitize_history_for_thinky(
        [
            {"role": "user", "content": "rates for FE in EU"},
            {
                "role": "assistant",
                "content": "let me check",
                "tool_calls": [
                    {"id": "call_1", "name": "emagine_sql_search", "args": {}},
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call_1",
                "content": "| country | avg |\n| NL | 620 |",
            },
            {"role": "assistant", "content": "NL sits at ~620."},
        ]
    )
    roles = [m["role"] for m in cleaned]
    assert roles == ["user", "assistant", "assistant"]
    assert all("tool_calls" not in m for m in cleaned)


def test_sanitize_flattens_anthropic_content_blocks() -> None:
    """Anthropic-shape list content ({type: text|tool_use|tool_result}) is
    flattened: text blocks concat with newlines, tool_use / tool_result
    blocks drop entirely. Turns that become empty after stripping are
    removed — a turn carrying only tool traffic is noise to a skill
    that has a different tool list.
    """
    from retrieval_agent.tools.definitions.thinky.factory import (
        _sanitize_history_for_thinky,
    )

    cleaned = _sanitize_history_for_thinky(
        [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "rates for FE engineers in EU"},
                ],
            },
            {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "toolu_vrtx_abc",
                        "name": "emagine_sql_search",
                        "input": {"query": "rates"},
                    },
                    {
                        "type": "tool_use",
                        "id": "toolu_vrtx_def",
                        "name": "emagine_vector_search",
                        "input": {"query": "rates"},
                    },
                ],
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "toolu_vrtx_abc",
                        "content": "| country | avg |",
                    }
                ],
            },
            {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "Here's what I found:"},
                    {"type": "text", "text": "NL sits at ~620."},
                ],
            },
        ]
    )
    assert len(cleaned) == 2
    assert cleaned[0] == {"role": "user", "content": "rates for FE engineers in EU"}
    assert cleaned[1]["role"] == "assistant"
    assert cleaned[1]["content"] == "Here's what I found:\nNL sits at ~620."


def test_sanitize_preserves_plain_text_and_drops_empty() -> None:
    """Plain-string content round-trips untouched; whitespace-only or
    empty content turns are dropped so we never ship a no-signal turn
    that still consumes budget toward the 50-message / 100 KB caps.
    """
    from retrieval_agent.tools.definitions.thinky.factory import (
        _sanitize_history_for_thinky,
    )

    cleaned = _sanitize_history_for_thinky(
        [
            {"role": "system", "content": "you are a helpful agent"},
            {"role": "user", "content": "hello"},
            {"role": "user", "content": "   "},
            {"role": "assistant", "content": ""},
            {"role": "assistant", "content": None},
            {"role": "assistant", "content": "hi!"},
        ]
    )
    assert cleaned == [
        {"role": "system", "content": "you are a helpful agent"},
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "hi!"},
    ]


def test_sanitize_drops_unknown_roles() -> None:
    """Future roles (``developer``, ``function``, …) are dropped rather
    than silently forwarded — the server only accepts
    user/assistant/system, and anything else would 4xx at request
    validation. Fail closed here so the tool wrapper surfaces a clean
    history instead of a rejected request.
    """
    from retrieval_agent.tools.definitions.thinky.factory import (
        _sanitize_history_for_thinky,
    )

    cleaned = _sanitize_history_for_thinky(
        [
            {"role": "user", "content": "hi"},
            {"role": "function", "content": "legacy-openai-function-shape"},
            {"role": "developer", "content": "future openai shape"},
            {"role": "assistant", "content": "hi!"},
        ]
    )
    assert [m["role"] for m in cleaned] == ["user", "assistant"]


async def test_explicit_configurable_conversation_history_is_sanitized() -> None:
    """Regression guard (PR review medium #2): when a caller pre-composes
    ``config.configurable.conversation_history`` (bypassing the
    ContextVar flow), the sanitizer MUST still run. Without this,
    external orchestrators can smuggle LRA tool traces into the
    outgoing payload and reproduce the exact cross-tenant tool-history
    bug the sanitizer was added to stop.
    """
    fake = _FakeClient(
        next_result=success(
            ActionResult(status="success", action_run_id="cid_explicit", latency_ms=1)
        )
    )
    tool, _ = build_skill_tool(
        skill=_skill(),
        client=fake,  # type: ignore[arg-type]
        artifact_url_prefix="/api/thinky-artifacts",
    )

    explicit_history = [
        {"role": "user", "content": "rates for FE engineers in EU"},
        {
            "role": "assistant",
            "content": "let me check",
            "tool_calls": [
                {"id": "call_sql", "name": "emagine_sql_search", "args": {}},
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "call_sql",
            "name": "emagine_sql_search",
            "content": "| country | avg_rate |\n| NL | 620 |",
        },
        # Anthropic list-shape content with a tool_use block — a shape
        # an upstream orchestrator could produce if it replays LangGraph
        # checkpoints verbatim.
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "NL sits at ~620."},
                {"type": "tool_use", "id": "toolu_x", "name": "emagine_vector_search", "input": {}},
            ],
        },
    ]

    await tool.ainvoke(
        {"prompt": "summarise that"},
        config={
            "configurable": {
                "thread_id": "cid_explicit",
                "conversation_history": explicit_history,
            }
        },
    )

    assert fake.last_call is not None
    ch = fake.last_call["conversation_history"]
    assert ch is not None
    # No tool role, no tool_calls, no list-shape content, no LRA tool
    # names leaking through as text. The contract here is identical to
    # the ContextVar path — medium #2 would regress if this test fails.
    for msg in ch:
        assert msg["role"] in {"user", "assistant", "system"}
        assert "tool_calls" not in msg
        content = msg["content"]
        assert isinstance(content, str)
        assert "tool_use" not in content.lower()
        assert "tool_result" not in content.lower()
    roles = [m["role"] for m in ch]
    assert "tool" not in roles
    # The salvageable assistant text ("NL sits at ~620.") survives
    # flattening; the tool_use block is stripped in-place.
    assistant_turns = [m["content"] for m in ch if m["role"] == "assistant"]
    assert any("NL sits at ~620" in text for text in assistant_turns)


async def test_tool_forwards_retrieval_context_and_user_id_from_config() -> None:
    """``retrieval_context`` / ``budget_ms`` flow off the runnable config,
    ``user_id`` off the request-scoped ContextVar set by the tool_node
    wrapper — matches how every other LRA tool reads per-request state."""
    from retrieval_agent.context.request_context import set_current_user_id

    set_current_user_id("u-42")
    try:
        fake = _FakeClient(
            next_result=success(ActionResult(status="success", action_run_id="cid_2", latency_ms=1))
        )
        tool, _ = build_skill_tool(
            skill=_skill(),
            client=fake,  # type: ignore[arg-type]
            artifact_url_prefix="/api/thinky-artifacts",
        )

        await tool.ainvoke(
            {"prompt": "p"},
            config={
                "configurable": {
                    "thread_id": "cid_2",
                    "retrieval_context": {"docs": [{"id": "d1"}]},
                    "budget_ms": 7000,
                }
            },
        )

        assert fake.last_call is not None
        assert fake.last_call["user_id"] == "u-42"
        assert fake.last_call["retrieval_context"] == {"docs": [{"id": "d1"}]}
        # Node override wins over the skill-derived default.
        assert fake.last_call["budget_ms"] == 7000
    finally:
        set_current_user_id("")


# ---------------------------------------------------------------------------
# Metadata
# ---------------------------------------------------------------------------


def test_build_skill_tool_metadata_flags_thinky_source_and_slash() -> None:
    tool, metadata = build_skill_tool(
        skill=_skill(),
        client=_FakeClient(next_result=success(None)),  # type: ignore[arg-type]
        artifact_url_prefix="/api/thinky-artifacts",
    )
    assert tool.name == "html-presentation"
    assert metadata.source == "thinky_actions"
    assert metadata.slash_command == "/create-html"
    assert metadata.category == ToolCategory.THINKY_ACTIONS
    assert metadata.internal is True
    # domain sentinel keeps the tool visible in ``/api/glass-box/tools``.
    assert metadata.domain == "internal"
    assert metadata.enabled_by_default is True
    assert metadata.is_visible_to_frontend is True


# ---------------------------------------------------------------------------
# Catalog ↔ registry sync
# ---------------------------------------------------------------------------


async def test_catalog_listener_adds_and_rebuilds_and_drops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = ToolRegistry()
    fake = _FakeClient(next_result=success(None))

    # ``sync_registry_with_catalog`` reads the global catalog — stub it so
    # we fire the listener directly via the catalog's add_listener API.
    from retrieval_agent.core.thinky_actions_catalog import get_catalog, reset_catalog

    reset_catalog()
    catalog = get_catalog()

    sync_registry_with_catalog(
        registry,
        client=fake,  # type: ignore[arg-type]
        artifact_url_prefix="/api/thinky-artifacts",
    )

    initial_skill = _skill(skill_id="deck")
    changed_skill = SkillDescriptor(
        id="deck",
        display_name="Deck v2",
        short_description="Different short description",
        slash_command="/deck-v2",
    )
    removed_skill_id = "deck"

    # Add
    catalog._fire_listeners(([initial_skill], [], []))
    assert registry.is_registered("deck")

    # Rebuild on change
    catalog._fire_listeners(([], [], [changed_skill]))
    # The registered tool carries the NEW short_description.
    entry = registry.get("deck")
    assert entry is not None
    assert entry.metadata.slash_command == "/deck-v2"

    # Drop on removal
    catalog._fire_listeners(([], [removed_skill_id], []))
    assert not registry.is_registered("deck")

    reset_catalog()


# ---------------------------------------------------------------------------
# Thinky-tool-batch detection in tool_node
# ---------------------------------------------------------------------------


class _RegisteredTool:
    """Minimal stand-in for a registry entry exposing .metadata.source."""

    def __init__(self, source: str) -> None:
        self.metadata = type("M", (), {"source": source})()


class _FakeRegistry:
    """Dict-backed registry for ``_batch_contains_thinky_tool`` tests.

    Real registry construction pulls a full catalog; this avoids the
    boilerplate — the helper only touches ``registry.get(name)`` and
    the returned entry's ``.metadata.source`` field.
    """

    def __init__(self, mapping: dict[str, str]) -> None:
        self._map = {name: _RegisteredTool(source) for name, source in mapping.items()}

    def get(self, name: str):
        return self._map.get(name)


def test_batch_contains_thinky_tool_detects_case_3_agent_pick() -> None:
    """Agent-picked Thinky skill → batch detector flips ``was_skill_dispatch`` True."""
    from retrieval_agent.graph.nodes.tool_node import _batch_contains_thinky_tool

    registry = _FakeRegistry(
        {
            "emagine_vector_search": "",  # native AKB tool, not Thinky
            "powerpoint-deck": "thinky_actions",  # registered via catalog
            "html-presentation": "thinky_actions",
        }
    )

    # Pure-retrieval batch → flag stays False.
    pending = [{"name": "emagine_vector_search"}]
    assert _batch_contains_thinky_tool(pending, registry=registry) is False

    # Single Thinky skill → flag flips.
    pending = [{"name": "powerpoint-deck"}]
    assert _batch_contains_thinky_tool(pending, registry=registry) is True

    # Mixed batch (AKB + Thinky) → flag flips, per the documented
    # trade-off in tool_node_fn's comment.
    pending = [
        {"name": "emagine_vector_search"},
        {"name": "powerpoint-deck"},
    ]
    assert _batch_contains_thinky_tool(pending, registry=registry) is True


def test_batch_contains_thinky_tool_handles_empty_and_unknown() -> None:
    """Edge cases: empty batch, missing tool, missing name field — all
    must return False without raising. These cover malformed state that
    a production race could produce (e.g. tool_call with empty args).
    """
    from retrieval_agent.graph.nodes.tool_node import _batch_contains_thinky_tool

    registry = _FakeRegistry({"powerpoint-deck": "thinky_actions"})

    assert _batch_contains_thinky_tool([], registry=registry) is False
    # Unknown name — registry.get() returns None, branch is guarded.
    assert _batch_contains_thinky_tool([{"name": "nonexistent"}], registry=registry) is False
    # Missing name key entirely — tc.get("name", "") yields "".
    assert _batch_contains_thinky_tool([{}], registry=registry) is False
