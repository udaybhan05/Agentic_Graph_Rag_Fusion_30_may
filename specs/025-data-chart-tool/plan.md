# Implementation Plan: Data Chart Tool and Chart Cost Tracking

**Branch**: `025-data-chart-tool` | **Date**: 2026-04-29 | **Spec**: [spec.md](./spec.md)  
**Input**: Feature specification from `/specs/025-data-chart-tool/spec.md`

## Summary

Add a new `data_chart` utility tool for numeric/categorical charts while preserving `mermaid_chart` for structural diagrams. The new tool mirrors the existing Mermaid utility-tool shape: Instructor-over-LiteLLM structured generation, Pydantic output model, validation/sanitisation, retry-on-validation-failure, `@tool` wrapper, fenced output, explicit loader/config registration, and feature-flag rollout.

The plan also retrofits chart-tool cost tracking into the existing Spec 022 `_cost_entries` pipeline for both `data_chart` and `mermaid_chart`. Each internal chart LLM attempt, including retry attempts that fail validation, emits a cost entry so the request-level cost breakdown remains complete.

Implementation is scoped to one LRA branch/spec and maps to the six Jira sub-tasks under AI-130: AI-623 through AI-628.

## Technical Context

**Language/Version**: Python 3.13+  
**Primary Dependencies**: Existing Pydantic v2, LangChain tool wrapper, Instructor, LiteLLM, LangGraph ToolNode, pytest  
**Storage**: No new storage. Cost entries use existing graph state, `ExecutionMeta.cost_breakdown`, Phoenix finalize span attributes, and existing Postgres `cost_records` persistence from Spec 022.  
**Testing**: pytest unit tests, YAML golden fixtures under `tests/golden/datasets/`, and opt-in live AG-UI integration tests.  
**Target Platform**: Existing LRA service runtime; no infrastructure or proxy changes.  
**Project Type**: Single Python service (`langgraph-retrieval-agents`).  
**Performance Goals**: No new hard latency target beyond existing utility-tool behavior; retries remain capped by tool config. Cost persistence remains non-blocking through existing Spec 022 flow.  
**Constraints**:
- `data_chart` ships disabled by default via `configs/tools.yaml`.
- Existing Mermaid behavior must not regress.
- Routing remains LLM-driven through native tool binding plus prompt guide.
- JSON output uses snake_case to match existing backend utility-tool convention.
- Composed chart secondary axis uses per-series `axis: "left" | "right"` unless later FE review requires an additive change.

## Constitution Check

No `.specify/memory/constitution.md` is present in this checkout, matching the `/specify` run's local scaffolding gap. Apply repository-local gates from the accepted spec and recon instead:

| Gate | Status | Justification |
|---|---|---|
| **Feature flag safety** | Pass | `data_chart` is disabled by default and must be absent from `bind_tools()` and `_build_tool_guide()` while disabled. |
| **Mermaid regression protection** | Pass | Mermaid remains the structural-diagram tool; retrofit is limited to usage/cost capture and must preserve fenced Mermaid output. |
| **Cost completeness** | Pass | Both chart tools emit `_cost_entries`, matching Spec 022 destination flow. |
| **Registration explicitness** | Pass | Plan updates all six explicit registration/config surfaces identified by recon. |
| **No proxy/FE scope creep** | Pass | Backend emits validated fenced chart JSON only; frontend rendering and proxy changes are out of scope. |

No gate violations. No complexity exceptions required.

## Project Structure

### Documentation (this feature)

```text
specs/025-data-chart-tool/
├── spec.md              # accepted feature spec
├── plan.md              # this file
├── checklists/
│   └── requirements.md  # specification quality checklist
└── tasks.md             # generated later by /speckit-tasks
```

### Source Code (repository root)

```text
# New files
src/retrieval_agent/tools/definitions/utility/data_chart.py
tests/unit/test_data_chart.py
tests/golden/datasets/data_chart_goldens.yaml

# Modified files
src/retrieval_agent/tools/definitions/utility/mermaid_chart.py
src/retrieval_agent/tools/definitions/utility/__init__.py
src/retrieval_agent/tools/registry/loader.py
src/retrieval_agent/core/config.py
configs/tools.yaml
tests/integration/test_live_agui.py

# Possible test-support modification if existing static YAML checks do not pick up the new dataset
tests/unit/test_gray_area_goldens.py
```

**Structure decision**: keep the new chart tool inside the existing utility tools package. Do not introduce a new chart package or shared abstraction until duplication proves meaningful during implementation. `data_chart.py` can mirror `mermaid_chart.py` directly for this first feature.

## Recon Pattern Citations

| Pattern | Evidence | Plan Use |
|---|---|---|
| Mermaid file anatomy | `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:443-491` | Mirror the module-level `@tool` wrapper and success/error return shape for `data_chart`. |
| Mermaid prompt/validation/sanitiser/retry structure | `mermaid_chart.py:109-158`, `183-337`, `345-386`, `425-434` | Build analogous data-chart prompt, validator, sanitiser, retry loop, and fix prompt. |
| Existing LLM helper | `_llm_helpers.py:21-30`, `39-60`, `52-55` | Use default model + Vertex kwargs through `get_tool_llm_config()`; do not add per-tool model override. |
| Mermaid current Instructor call | `mermaid_chart.py:372-397` | Replace plain `create()` with usage-returning call during cost retrofit. |
| Usage extraction precedent | `src/retrieval_agent/generation/llm.py:687-705`, `737-760` | Use `create_with_completion()` and extract `completion.usage` token counts. |
| Cost collection API | `src/retrieval_agent/graph/cost_tracking.py:18-43`, `169-213` | Use `collect_tool_cost_entry(build_cost_entry(...))` inside chart tools. |
| Perplexity cost precedent | `_perplexity_factory.py:94-132` | Compute or obtain cost before collecting the built entry. |
| Cost destination flow | `finalize.py:1031-1070`, `1087-1117`, `1356-1364`, `1390-1415` | Verify chart costs appear in state, `ExecutionMeta`, Phoenix attrs, and `cost_records`. |
| Explicit utility registration | `loader.py:520-529`, `606-629`; `utility/__init__.py:3-18`; `core/config.py:495-506`; `configs/tools.yaml:551-569` | Add the six registration/config touch points. |
| Routing guidance | `agent.py:1068-1109`, `1096-1107`, `1597-1646`, `1958-2019` | Put routing text in `usage_guidance_for_llm`, not only `prompt_description`. |
| Feature flag behavior | `loader.py:606-629`; `agent.py:1958-2019`; `_build_tool_guide()` at `agent.py:1068-1109` | Test enabled/disabled visibility in registry, bind tools, and guide. |
| Snake_case convention | `request_clarification.py:34-47`, `82-89`; `date_time.py:56-63`; `currency_converter.py:73-82` | Keep chart JSON keys snake_case. |
| Existing chart/live integration surface | `tests/integration/test_live_agui.py:421-432`, `444-449` | Extend live AG-UI chart coverage with a data-chart prompt. |
| Golden dataset precedent | `tests/golden/datasets/gate_golden.yaml:1-22`; `tests/unit/test_gray_area_goldens.py:1-6`, `26-60` | Add YAML goldens and static validation. |

## Technical Approach by Requirement Group

### A. Data-chart tool module (FR-001 through FR-011) — AI-623

**Approach**:
- Create `src/retrieval_agent/tools/definitions/utility/data_chart.py`.
- Define Pydantic models for `DataChartSpec`, series entries, and options.
- Support chart families: `bar`, `line`, `area`, `pie`, `scatter`, `radar`, `composed`.
- Keep JSON field names snake_case.
- Model `axis` on each series as `"left"` or `"right"` for composed chart secondary-axis support.
- Add a data-chart system prompt with chart-type selection guidance and strict JSON-output guardrails.
- Add sanitisation before validation:
  - Strip markdown/code fences.
  - Trim string values.
  - Coerce numeric strings to numbers where safe.
  - Reject non-numeric placeholders such as `"n/a"` for series values.
- Add validation:
  - Chart type enum.
  - Non-empty data.
  - `x_key` present in every row.
  - Every `series.key` present in every row.
  - Series values numeric.
  - Pie charts limited to seven rows.
  - `value_format` matches the accepted pattern.
- Retry generation with validation issues appended as corrective context, mirroring Mermaid's fix-prompt loop.
- Return success as fenced `data-chart` JSON and failure as a structured error dict.

**Dependencies**:
- Can start first.
- Cost tracking can be layered into the generation call once the basic tool shape exists.

**Acceptance focus**:
- Pydantic round-trip for all chart types.
- Validator/sanitiser branches.
- Retry limit and error output.

### B. Tool registration and feature flag (FR-013 through FR-016) — AI-624

**Approach**:
- Export `data_chart_tool` from `src/retrieval_agent/tools/definitions/utility/__init__.py`.
- Import `data_chart_tool` in `_load_utility_tools` in `src/retrieval_agent/tools/registry/loader.py`.
- Add enabled-gated `ToolMetadata(id="data_chart", ...)` registration near the Mermaid registration block.
- Add `data_chart` field to `UtilityToolsConfig` in `src/retrieval_agent/core/config.py`.
- Add `configs/tools.yaml` entry with `enabled: false` initially.
- Add `usage_guidance_for_llm` that explicitly routes:
  - Numeric/categorical chart requests to `data_chart`.
  - Process/relationship/sequence/flowchart diagram requests to `mermaid_chart`.
- Include `usage_guidance_for_fe` because it is present in the Mermaid YAML template, even though recon found Mermaid's loader does not currently copy it into `ToolMetadata`.

**Dependencies**:
- Depends on the tool symbol existing, but can be developed in parallel with late binding if imports are staged carefully.

**Acceptance focus**:
- Registry lookup resolves `data_chart` when enabled.
- Disabled tool is absent from bound tools and prompt guide.
- Enabled tool appears in both.

### C. Cost tracking retrofit (FR-017 through FR-022) — AI-625

**Approach**:
- Switch `mermaid_chart` generation from plain Instructor `create()` to `create_with_completion()`.
- Use the same usage-extraction shape as `generate_structured_with_usage()`:
  - `completion.usage.prompt_tokens`
  - `completion.usage.completion_tokens`
  - `completion.usage.total_tokens`
- Apply the same pattern in `data_chart`.
- Build one cost entry per internal LLM attempt, including validation-failed attempts that trigger retries.
- Use `origin="lra"`, `node_name="tool"`, and `tool_name` set to the chart tool name.
- Prefer provider/model/cost information available from the completion object where available; otherwise compute cost via the existing LiteLLM pricing path/fallback pattern.
- Do not add new persistence paths. Existing `tool_node` collection and `finalize` persistence carry entries downstream.

**Dependencies**:
- Requires generation call sites in both chart tools.
- Should land before final integration tests so costs can be asserted end-to-end.

**Acceptance focus**:
- `_cost_entries` populated for both tools.
- Retry attempts included.
- Entries contain provider, model, tool name, input/output tokens, USD cost.
- Existing finalize path exposes chart entries in `ExecutionMeta.cost_breakdown`, Phoenix `execution.*` attrs, and `cost_records`.

### D. Unit coverage (FR-023) — AI-626

**Approach**:
- Create `tests/unit/test_data_chart.py`.
- Use `tests/unit/test_tool_loader.py` mock/patch style for config/loader tests.
- Mock Instructor client calls; no live LLM in unit tests.
- Cover:
  - Pydantic round-trip for all seven chart types.
  - Validator branches.
  - Sanitiser branches.
  - Retry loop max attempts and lower retry temperature.
  - Feature flag behavior where practical.

**Dependencies**:
- Requires enough of the tool module to import and call validators/sanitiser.
- Feature flag tests depend on registration work.

**Acceptance focus**:
- `pytest tests/unit/test_data_chart.py -v` passes.
- No live network/LLM dependencies.

### E. Routing goldens (FR-024 through FR-026) — AI-627

**Approach**:
- Create `tests/golden/datasets/data_chart_goldens.yaml`.
- Include positive `data_chart` cases:
  - monthly revenue line chart
  - quarterly headcount stacked bar chart
  - market-share pie chart
  - price/demand scatter chart
  - vendor radar chart
  - revenue bars plus growth-rate line composed chart
- Include positive `mermaid_chart` cases:
  - deployment flow
  - authentication sequence
  - team-role relationship map
- Include regression cases:
  - CPU usage over time must select `data_chart`.
  - OAuth flow diagram must select `mermaid_chart`.
- Static pytest checks validate fixture shape and expected tool names.
- If an existing golden runner can execute tool selection deterministically enough, wire the dataset into that runner; otherwise keep static validation in this phase and document live routing in integration tests.

**Dependencies**:
- Depends on registration guidance text and feature-flag behavior.
- Can be written before live integration.

**Acceptance focus**:
- Fixture set covers both tools and wrong-tool regressions.
- Target pass rate is at least 90% when executable routing goldens are run.
- Mermaid regression cases stay green.

### F. Live AG-UI integration coverage (FR-027) — AI-628

**Approach**:
- Extend `tests/integration/test_live_agui.py` near the existing Mermaid chart test query.
- Add a numeric/comparison prompt expected to trigger `data_chart`.
- Enable the tool for this live test path.
- Assert:
  - event stream non-empty
  - text response non-empty
  - `data_chart` was selected
  - fenced `data-chart` JSON is present and parseable
- Do not require FE rendering verification.

**Dependencies**:
- Depends on implementation, registration, and feature-flag behavior.
- Uses real LLM selection, so keep as integration coverage, not a unit gate.

**Acceptance focus**:
- Live integration can select and execute data-chart through the real agent flow.

## File-Level Change Plan

### New files

| File | Purpose | Jira |
|---|---|---|
| `src/retrieval_agent/tools/definitions/utility/data_chart.py` | New data-chart utility tool with schema, prompt, sanitiser, validator, retry loop, cost tracking, and `@tool("data_chart")` wrapper. | AI-623, AI-625 |
| `tests/unit/test_data_chart.py` | Unit tests for schema, sanitiser, validator, retry loop, cost entry emission, and feature flag behavior where feasible. | AI-626 |
| `tests/golden/datasets/data_chart_goldens.yaml` | Chart-routing fixture dataset for data-chart vs Mermaid split. | AI-627 |

### Modified files

| File | Planned change | Evidence / Pattern | Jira |
|---|---|---|---|
| `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py` | Retrofit `create_with_completion()` usage extraction and `_cost_entries` emission while preserving existing Mermaid output. | Current call at `mermaid_chart.py:372-397`; output at `470-483`; usage precedent `llm.py:737-760`. | AI-625 |
| `src/retrieval_agent/tools/definitions/utility/__init__.py` | Export `data_chart_tool`. | Existing utility export pattern at `utility/__init__.py:3-18`. | AI-624 |
| `src/retrieval_agent/tools/registry/loader.py` | Import and register `data_chart_tool` with enabled gate and metadata. | Utility imports at `loader.py:520-529`; Mermaid registration at `606-629`. | AI-624 |
| `src/retrieval_agent/core/config.py` | Add `data_chart` to `UtilityToolsConfig`. | Current config fields at `core/config.py:495-506`; `SingleToolConfig` at `454-469`. | AI-624 |
| `configs/tools.yaml` | Add disabled-by-default `data_chart` entry with guidance and tool config. | Mermaid template at `configs/tools.yaml:551-569`. | AI-624 |
| `tests/integration/test_live_agui.py` | Add live data-chart query/assertions. | Mermaid query at `test_live_agui.py:421-432`; assertions at `444-449`. | AI-628 |
| `tests/unit/test_gray_area_goldens.py` or new golden-specific test | Ensure new YAML golden fixture is statically validated if current checks do not include it. | YAML validation precedent at `test_gray_area_goldens.py:1-6`, `26-60`. | AI-627 |

## Work Sequencing and Dependencies

```text
AI-623  Implement data_chart module
   │
   ├──► AI-624  Register data_chart + feature flag
   │        │
   │        ├──► AI-627  Routing goldens
   │        └──► AI-628  Live AG-UI integration
   │
   ├──► AI-625  Cost tracking retrofit for data_chart + mermaid_chart
   │        │
   │        └──► AI-626  Unit tests for cost-entry behavior
   │
   └──► AI-626  Unit tests for schema/validation/sanitiser/retry
```

### Recommended PR / commit order

1. **AI-623** — Implement `data_chart.py` with schema, prompt, sanitiser, validator, retry loop, fenced output, and mocked internal generation seams.
2. **AI-624** — Wire registration/config with `enabled: false`; verify disabled state does not expose the tool.
3. **AI-625** — Add cost entry emission in `data_chart`; retrofit `mermaid_chart`; add focused cost tests alongside AI-626 if implementation is tightly coupled.
4. **AI-626** — Complete unit coverage for chart module behavior and feature flag edge cases.
5. **AI-627** — Add routing golden dataset/static validation after guidance text stabilizes.
6. **AI-628** — Extend live AG-UI integration after registration and tool output are stable.

## Validation Plan

### Unit

- `pytest tests/unit/test_data_chart.py -v`
- Existing loader/config tests relevant to utility registration, or targeted new assertions using the same mock style.
- Focused Mermaid cost retrofit tests, either in a new chart-cost test or existing Mermaid test file if one is introduced.

### Golden/static

- Static validation for `tests/golden/datasets/data_chart_goldens.yaml`.
- Existing golden/static checks to ensure new dataset shape is accepted.
- Executable routing pass-rate check if a deterministic enough runner exists in this repo at implementation time.

### Integration

- Live AG-UI data-chart flow with feature flag enabled.
- Mermaid live query remains green.
- Manual or scripted Phoenix/runtime verification for chart-tool LiteLLM spans remains a non-blocking observability check because recon found no Mermaid-specific span test fixture.

### Cost flow

- Tool invocation produces `_cost_entries`.
- Final response metadata includes chart cost line item in `ExecutionMeta.cost_breakdown`.
- Phoenix finalize span attributes include chart cost totals/breakdown.
- Postgres `cost_records` receives chart line items when metadata pool is available.

## Risks and Mitigations

| Risk | Mitigation |
|---|---|
| **Routing nondeterminism between chart tools** | Keep routing guidance explicit and add goldens for positive and wrong-tool cases. Treat ≥90% pass rate as the acceptance target from spec. |
| **Mermaid regression from cost retrofit** | Keep Mermaid output path unchanged except generation call wrapper and cost collection. Add regression tests for fenced output and validation/retry behavior. |
| **Cost tracking double-count or missed retry cost** | Emit cost entry once per LLM attempt, immediately after completion usage is available. Include validation-failed attempts before retrying. |
| **Provider cost unavailable from completion** | Fall back to existing LiteLLM pricing behavior/pattern and record source consistently with current cost tracking. Do not fail chart generation solely because cost computation fails. |
| **Phoenix runtime span uncertainty** | Existing LiteLLM instrumentation should trace calls, but Mermaid-specific receipt lacks a test fixture. Add manual runtime verification to rollout checklist rather than blocking implementation. |
| **Golden runner ambiguity** | Start with YAML dataset + static pytest validation, matching accepted assumption. If team unifies goldens before implementation, adapt dataset registration without changing chart tool scope. |
| **Composed secondary-axis contract mismatch** | Use per-series `axis` as accepted default. Keep schema additive so FE review can adjust labels or constraints without rewriting core chart data. |
| **Feature flag accidentally exposes tool before FE readiness** | Default `enabled: false`; add tests for absence from registry/bind_tools/guide when disabled. |

## Out of Scope

- Frontend Recharts rendering.
- Proxy/backend gateway changes.
- Mermaid pie/composed-chart deprecation.
- Per-tool model override support.
- New chart-specific graph state, hooks, or storage.
- New cost persistence mechanism beyond existing Spec 022 `_cost_entries` flow.

## Open Questions / Watch Items

- **Golden execution path**: Spec assumes YAML under `tests/golden/datasets/` with static pytest validation. If the team standardizes a different executable runner before implementation, wire the same cases into that runner.
- **Phoenix verification**: Recon supports auto-tracing through LiteLLM, but no test proves Mermaid-specific Phoenix receipt. Plan includes runtime verification as a rollout check.
- **Composed chart axis semantics**: The accepted default is per-series `axis: "left" | "right"`. FE review may request naming or domain constraints, but no blocking question remains for backend planning.

## Re-evaluation post-design

The implementation plan stays within the accepted spec and recon constraints:

- One service only (`langgraph-retrieval-agents`).
- No production code generated during planning.
- No new infrastructure.
- New tool disabled by default.
- Cost tracking uses existing Spec 022 surfaces.
- Mermaid remains the structural diagram tool.

Proceed to `/speckit-tasks` after review.
