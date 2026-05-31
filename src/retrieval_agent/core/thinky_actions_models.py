"""Pydantic mirror of the Thinky Actions OpenAPI schema.

Hand-written; CI contract test guards drift against the live ``/openapi.json``.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ArtifactFile(BaseModel):
    """One file inside a multi-file artifact folder."""

    model_config = ConfigDict(extra="ignore")

    path: str = Field(description="Folder-relative POSIX path.")
    basename: str = Field(description="Basename of ``path``.")
    size_bytes: int = Field(description="File size in bytes.")
    content_type: str = Field(description="MIME type inferred from extension.")
    name: str | None = Field(
        default=None,
        description="[Deprecated] Alias of ``path``; nullable for forward-compat.",
    )


class ArtifactResponse(BaseModel):
    """Metadata for a generated artifact (single-file or multi-file folder).

    Every legacy alias is nullable: multi-file runs legitimately return
    ``None`` on ``path`` / ``url`` because there is no single primary file.
    """

    model_config = ConfigDict(extra="ignore")

    primary_name: str | None = Field(default=None, description="Basename of the primary file.")
    primary_path: str | None = Field(
        default=None, description="Folder-relative POSIX path of the primary file."
    )
    primary_url: str | None = Field(
        default=None,
        description="Direct URL for single-file runs; ``None`` on multi-file (see ``zip_url``).",
    )
    zip_url: str | None = Field(
        default=None,
        description="Bundle URL for multi-file runs; ``None`` on single-file / empty.",
    )
    files: list[ArtifactFile] = Field(
        default_factory=list,
        description="Every file in the folder, sorted by relative path.",
    )
    folder: str | None = Field(default=None, description="Per-invocation folder name.")

    name: str | None = Field(default=None, description="[Deprecated] Alias of ``primary_name``.")
    path: str | None = Field(
        default=None,
        description="[Deprecated] Alias of ``primary_url``; ``None`` on multi-file.",
    )
    url: str | None = Field(
        default=None,
        description="[Deprecated] Alias of ``primary_url``; ``None`` on multi-file.",
    )
    content_type: str | None = Field(default=None, description="MIME type of the primary file.")
    size_bytes: int | None = Field(default=None, description="Size of the primary file in bytes.")

    # Spec 024 Track A — plan-as-canonical-artifact fields. Populated only
    # when the upstream skill ran on the planner+renderer path; legacy
    # ``mode: llm_loop`` runs leave these ``None``. ``extra="ignore"`` on
    # the parent model means an upstream that emits unknown plan-related
    # fields doesn't blow up the validator.
    plan_id: str | None = Field(
        default=None,
        description=(
            "Identifier of the persisted plan that produced this artifact. "
            "Used as the ``prior_plan_id`` for ``POST /api/v1/skills/edit`` on "
            "iteration. ``None`` for legacy LLM-loop skill responses."
        ),
    )
    plan_summary: dict[str, Any] | None = Field(
        default=None,
        description=(
            "4-bullet inline summary surfaced in the FE tool-details collapsible. "
            "Schema: ``{title, slide_count|None, section_count|None, summary_bullets[4]}``."
        ),
    )
    plan_url: str | None = Field(
        default=None,
        description=(
            "URL the FE GETs (via the GBBE proxy) to fetch the full plan on "
            "expand. ``None`` for legacy-path skills."
        ),
    )


class SkillDescriptor(BaseModel):
    """Slim skill descriptor returned by ``GET /api/v1/skills``."""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(description="Stable skill identifier.")
    display_name: str = Field(description="Human-friendly name for FE menus.")
    short_description: str = Field(
        description="≤140-char summary used as the tool description to the LLM.",
    )
    slash_command: str | None = Field(
        default=None, description="Canonical slash command for the FE palette."
    )
    category: str | None = Field(default=None, description="Coarse grouping for FE filters.")
    visibility: Literal["public", "internal"] = Field(
        default="public",
        description="``public`` is default; ``internal`` requires the shared secret.",
    )
    expected_latency_ms: int = Field(
        default=15000,
        description="Wall-clock estimate driving the client budget multiplier.",
    )
    idempotent: bool = Field(
        default=False, description="Safe to re-run with identical inputs when True."
    )
    parameters: dict[str, Any] = Field(
        default_factory=lambda: {"type": "object", "properties": {}, "required": []},
        description="JSON-Schema-shaped parameter spec.",
    )


class UsageBreakdown(BaseModel):
    """Per-skill-call token + cost totals propagated from Thinky Actions."""

    model_config = ConfigDict(extra="ignore")

    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_tokens: int = 0
    cache_read_tokens: int = 0
    reasoning_tokens: int = 0
    input_cost_usd: float = 0.0
    output_cost_usd: float = 0.0
    total_cost_usd: float = 0.0
    iterations: int = 0
    model: str = ""
    fallback_used: bool = False


class ClarificationSuggestion(BaseModel):
    """One option a user can pick after a clarification request.
    Mirrors thinky-actions's ``ClarificationSuggestion``."""

    model_config = ConfigDict(extra="ignore")

    label: str
    restated_request: str
    expected_outcome: str | None = None


class ClarificationPayload(BaseModel):
    """Structured clarification surfaced when a skill needs user input
    before it can proceed (``ActionResult.status == "needs_clarification"``).
    Replaces the legacy "agent calls request_clarification after parsing
    error.details.suggestions" round-trip — the FE renders this directly."""

    model_config = ConfigDict(extra="ignore")

    code: str
    rationale: str
    suggestions: list[ClarificationSuggestion] = Field(default_factory=list)


class ActionResult(BaseModel):
    """Shared response envelope for ``/execute_fe`` and ``/execute_lra``."""

    model_config = ConfigDict(extra="ignore")

    status: Literal["success", "failure", "needs_input", "needs_clarification"] = Field(
        description="Overall execution status."
    )
    artifact: ArtifactResponse | None = Field(
        default=None, description="Primary artifact the skill produced, if any."
    )
    display: dict[str, Any] | None = Field(
        default=None, description="Optional structured hint for FE rendering."
    )
    error: dict[str, Any] | None = Field(
        default=None, description="Structured error detail when ``status='failure'``."
    )
    clarification: ClarificationPayload | None = Field(
        default=None,
        description=(
            "Populated when ``status='needs_clarification'``. Carries the "
            "rationale + structured suggestions the FE renders as a "
            "clickable card. ``None`` for every other status."
        ),
    )
    latency_ms: int = Field(default=0, description="Executor wall-clock (ms).")
    action_run_id: str = Field(
        description="Echoes ``conversation_id`` when supplied, else a fresh UUID.",
    )
    usage: UsageBreakdown | None = Field(
        default=None,
        description="Per-skill-call token + cost totals; ``None`` on failure paths.",
    )
