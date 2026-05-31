# Implementation Plan: Thinky Actions Skills Integration

**Branch**: `021-thinky-actions-skills` | **Date**: 2026-04-22 | **Spec**: [spec.md](./spec.md)
**Input**: Feature specification from `/specs/021-thinky-actions-skills/spec.md`

## Summary

Integrate the external Thinky Actions service into LRA so that remote "skills" (HTML presentations, landing pages, PowerPoint decks, future additions) become first-class capabilities inside the retrieval-agent graph. Two invocation paths are supported: **case 3** (free text) — skills are bound alongside AKB retrieval tools and selected by the agent LLM via native tool-calling; **case 2** (slash command) — a user message beginning with `/<slash-command>` is parsed in `route_entry` and dispatched directly to the matching tool, bypassing the conversational gate, agent, and reflect steps. A small number of surgical adjustments (a `was_skill_dispatch` state flag, a `zero_cost_tools` entry, a `max_result_chars` override) prevent interference with the judge, cross-session preference extractor, iteration budget, and tool-result capping — all identified by a targeted validation pass against the existing graph.

## Technical Context

**Language/Version**: Python 3.13+ (matches repo baseline)
**Primary Dependencies**: LangGraph 1.0+, LangChain Core (`BaseTool`, `convert_to_openai_messages`), LiteLLM 1.83+, FastAPI 0.115+, HTTPX 0.27+ (HTTP/2), Instructor 1.14+, Pydantic v2
**Storage**: None new. Catalog lives in-process (TTL cache, 5 min). Artifacts are owned by Thinky Actions; LRA only holds ephemeral metadata in `ToolMessage.content`.
**Testing**: `pytest` unit suite with `pytest-httpx` for client tests; existing `make test-int` harness for graph-level integration; optional dockerized contract test against thinky-actions `docker-compose.local.yml`.
**Target Platform**: Linux containers on GKE (existing `thinky-actions.ignition-internal.svc.cluster.local`), local dev via `make docker-dev`.
**Project Type**: Web service (existing single-project layout under `src/retrieval_agent/`).
**Performance Goals**: Case 2 dispatch adds ≤ 20 ms of overhead vs a bare tool call (no gate LLM, no agent LLM). Case 3 adds no measurable overhead beyond the existing `bind_tools()` cost (descriptions are ≤ 140 chars each). Catalog refresh is background, off the request path.
**Constraints**:
- Must not regress the golden-suite regression on any non-skill flow with `THINKY_ACTIONS__ENABLED=false`.
- Must not alter `PublicState` schema in a way that breaks the FE; artifacts reach FE via existing `messages` carrier.
- Must not send any header intended for server-internal overrides (`X-Thinky-Model-Override` is forbidden).
- Must not leak the Thinky internal URL or shared secret to FE — artifact URL is rewritten to GBBE-relative before emission.
- Client timeout 130 s (server hard cap 120 s); no 5xx retries.
**Scale/Scope**: 3 initial published skills (`html-presentation`, `html-landing-pages`, `powerpoint-deck`) growing over time. Catalog size expected to stay well under 100 skills. Call volume gated by user invocations (single digits per conversation, not a high-QPS path).

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

The repository's `.specify/memory/constitution.md` is the unmodified template with placeholder sections — no ratified principles are defined. As such, there are no binding project-level gates to evaluate. Recording this explicitly so downstream `/speckit.tasks` and `/speckit.analyze` runs are not surprised.

General engineering gates we choose to honour for this feature (self-imposed, derived from existing CLAUDE.md guidance):

| Gate | Status | Notes |
|---|---|---|
| No regression in existing graph flows when feature flag off | Pass (design intent; verified in Phase 2 tests) | `THINKY_ACTIONS__ENABLED=false` short-circuits catalog fetch, tool binding, and slash parsing. |
| Auto-instrumentation hygiene (no Phoenix span clutter) | Pass | Thinky outbound HTTPX spans are already filtered by the existing `_should_filter_span()` in `observability/client.py`. |
| Secret handling | Pass | Secret loaded via Pydantic settings from `THINKY_ACTIONS__PROXY_SECRET`, same mechanism as `KNOWLEDGE_BASE__PROXY_SECRET`. Never logged. |
| Config-driven behaviour | Pass | All knobs (base URL, timeouts, TTL, enabled) live in `configs/infra.yaml` + env overrides. |
| Minimal surface area for change | Pass | Additive: 4 new files, 1 new graph node, 6 file modifications. No refactors bundled in. |

**Re-check after Phase 1**: All gates still pass. See end of Phase 1 section below.

## Project Structure

### Documentation (this feature)

```text
specs/021-thinky-actions-skills/
├── plan.md              # This file (/speckit.plan output)
├── spec.md              # Feature specification (/speckit.specify output)
├── research.md          # Phase 0 — design decisions and rationale
├── data-model.md        # Phase 1 — entity + request/response + state additions
├── quickstart.md        # Phase 1 — local boot, smoke test, rollback
├── contracts/           # Phase 1 — outbound API contract + internal config/state contract
│   ├── thinky_actions_api.md      # GET /skills, POST /execute_lra shapes
│   ├── lra_tool_wrapper.md        # LRA-side tool wrapper return shape + URL rewrite
│   └── config_and_state.md        # Config keys, env vars, RetrievalState additions
├── checklists/
│   └── requirements.md  # Spec-quality checklist (already done)
└── tasks.md             # Phase 2 output (NOT created here; /speckit.tasks)
```

### Source Code (repository root)

Feature is additive + surgical. New files and modified files listed together so the reader can see the whole touch surface:

```text
src/retrieval_agent/
├── core/
│   ├── thinky_actions_client.py        # NEW — httpx AsyncClient, list_skills + execute_lra
│   ├── thinky_models.py                # NEW — Pydantic SkillDescriptor, Artifact, ActionResult, ExecuteLRARequest
│   ├── thinky_catalog.py               # NEW — in-process catalog cache + 5-min refresh loop
│   ├── config.py                       # MODIFIED — add ThinkyActionsSettings block
│   ├── http_client.py                  # UNCHANGED — reference pattern only
│   └── instance_metadata.py            # UNCHANGED — reference pattern only
├── graph/
│   ├── retrieval_graph.py              # MODIFIED — slash detection in route_entry; new skill_dispatch edge; zero_cost_tools lookup honours Thinky IDs
│   ├── state.py                        # MODIFIED — add was_skill_dispatch: bool and skill_dispatch_request dict to RetrievalState
│   └── nodes/
│       ├── skill_dispatch.py           # NEW — parses state.skill_dispatch_request, calls the bound BaseTool, emits ToolMessage
│       ├── agent.py                    # MODIFIED — bind_tools(akb_tools + thinky_tools) when THINKY_ACTIONS__ENABLED
│       └── finalize.py                 # MODIFIED — gate extract_preference_signals() + online-eval dispatch on was_skill_dispatch
├── tools/
│   └── registry/
│       ├── registry.py                 # MODIFIED — register dynamically-added Thinky tools; expose in /tools listing
│       └── thinky_loader.py            # NEW — SkillDescriptor[] → BaseTool[] factory; pydantic.create_model on parameters schema
├── api/
│   ├── dependencies.py                 # MODIFIED — lifespan hook: boot catalog (non-blocking failure), start refresh task
│   └── routes/
│       └── tools.py                    # MODIFIED — merge thinky tools into public listing when enabled
├── server.py                           # UNCHANGED (FastAPI factory; lifespan comes from dependencies.py)
configs/
├── infra.yaml                          # MODIFIED — thinky_actions: { base_url, proxy_secret, timeout_s, connect_timeout_s, catalog_ttl_s, enabled }
└── tools.yaml                          # MODIFIED — per-tool overrides for Thinky skills (max_result_chars: 0, zero_cost: true)

tests/
├── unit/
│   ├── test_thinky_actions_client.py   # NEW — pytest-httpx; auth headers, retry, circuit-breaker, caps
│   ├── test_thinky_loader.py           # NEW — JSON Schema → BaseTool; round-trip a fixture catalog
│   ├── test_slash_parser.py            # NEW — slash detection edge cases
│   ├── test_skill_dispatch_node.py     # NEW — dispatch without agent loop, ToolMessage shape, URL rewrite
│   └── test_finalize_gating.py         # NEW — was_skill_dispatch guards prefs + online eval
├── integration/
│   └── test_thinky_roundtrip.py        # NEW (opt-in) — case 2 + case 3 against docker-compose.local.yml
└── fixtures/
    └── thinky_catalog_sample.json      # NEW — 3-skill fixture mirroring the live catalog shape
```

**Structure Decision**: Single-project layout (existing). No new top-level directories. New module surface is confined to `core/thinky_*`, `graph/nodes/skill_dispatch.py`, `tools/registry/thinky_loader.py`, and a small block in `configs/`. This matches the pattern used for the KB client (`core/http_client.py`) and the instance metadata cache (`core/instance_metadata.py`).

## Phase 0 — Outline & Research

See [research.md](./research.md). Covers eight design decisions with alternatives and rationale:

1. Slash-parsing location: `route_entry` (before gate) vs inside `conversational_gate` vs in `agent_node`.
2. Case-2 graph shape: dedicated `skill_dispatch` node (chosen) vs synthesizing an AIMessage with pre-formed tool_calls vs short-circuit inside `agent_node`.
3. Tool factory strategy: `pydantic.create_model` from descriptor `parameters` (chosen) vs hand-rolled model-per-skill vs `datamodel-code-generator` at build time.
4. Catalog refresh pattern: in-process TTL cache + asyncio task (mirror `instance_metadata`) vs APScheduler vs externalised to a cron sidecar.
5. Conversation history source: distilled view (chosen) vs raw checkpointer history vs fresh summarization.
6. Retry semantics: reuse `_request_with_retry` from `core/http_client.py` with `max_5xx_retries=0` (chosen) vs a new retry helper.
7. Artifact URL rewrite location: inside tool wrapper `_arun` before returning `ToolMessage` (chosen) vs post-processing in `tool_node` vs late mutation in the AG-UI event emitter.
8. Failure envelope for the agent: structured `ToolMessage` JSON `{status, error, error_code}` (chosen) vs raising from `_arun` and relying on `ToolNode(handle_tool_errors=True)`.

All eight decisions resolved. No `NEEDS CLARIFICATION` markers remain.

## Phase 1 — Design & Contracts

**Prerequisites**: research.md complete.

### Artifacts produced

- [data-model.md](./data-model.md) — Pydantic model definitions (SkillDescriptor, Artifact, ActionResult, ExecuteLRARequest, plus the RetrievalState additions).
- [contracts/thinky_actions_api.md](./contracts/thinky_actions_api.md) — request/response examples for the two outbound endpoints; header contract; error shapes.
- [contracts/lra_tool_wrapper.md](./contracts/lra_tool_wrapper.md) — the tool wrapper's input/output contract with the rest of the graph (ToolMessage JSON shape, URL rewrite rule, error shape).
- [contracts/config_and_state.md](./contracts/config_and_state.md) — config keys, env vars, RetrievalState field additions, feature-flag semantics.
- [quickstart.md](./quickstart.md) — how to run the integration locally end-to-end (docker-compose from thinky-actions repo + LRA on `make agent-real`), plus rollback instructions.

### Agent context update

Run `.specify/scripts/bash/update-agent-context.sh claude` after plan approval to inject the technology additions (Thinky Actions, `THINKY_ACTIONS__*` env vars, new client module) into `CLAUDE.md`'s auto-managed block.

### Constitution re-check (post-design)

All gates from the pre-design check still pass. The design adds one new graph node (`skill_dispatch`), one new state field (`was_skill_dispatch`), one new config block, and one new feature flag — all additive. No refactors, no behaviour changes for non-skill traffic.

## Complexity Tracking

No Constitution violations to justify. One design choice worth flagging for review, though it is not a violation:

| Item | Why it is non-trivial | Why the simpler alternative was rejected |
|---|---|---|
| Slash detection lives inside `route_entry`, not inside `conversational_gate` | Adds a small branch to a routing function that is already load-bearing | Putting it in the gate means the spec-020 lane classifier would see `/create-deck about Q4` and try to classify the trailing prose as a retrieval intent — a silent mismatch that would only surface as weird verifier decisions. Catching the slash before the gate is the correct layering. |
| `skill_dispatch` as a dedicated node (not a synthesised tool call through the agent loop) | Adds one node to the graph | Synthesising an AIMessage-with-tool-calls would still invoke `agent_node` on the round after `reflect`, wasting a reasoning LLM call whose output is already final (the artifact). The dedicated node is cheaper and clearer. |
| `max_result_chars: 0` override in tools.yaml for Thinky tools | Deviates from per-tool default capping | The default cap (applied by `tool_node`'s two-phase result-capping) can truncate a ToolMessage content field carrying the 1.6 MB landing-page metadata envelope. Silent truncation would lose the artifact URL. Opting out of capping is safer than guessing a fixed higher cap. |
