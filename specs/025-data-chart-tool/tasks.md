# Tasks: Data Chart Tool and Chart Cost Tracking

**Input**: Design documents from `/specs/025-data-chart-tool/`  
**Prerequisites**: `spec.md`, `plan.md`, `docs/recharts-recon.md`

**Tests**: Tests are explicitly required by the spec and plan. Test tasks are grouped under the Jira sub-task that owns the review unit.

**Organization**: Tasks are grouped by Jira sub-task, matching the implementation breakdown under AI-130. No task spans more than one Jira sub-task. Execution order follows `plan.md`: AI-623 → AI-624 → AI-625 → AI-626 → AI-627 → AI-628.

## Format: `[ID] [P?] [Jira] [Story?] Description with file path`

- **[P]**: Can run in parallel with other tasks in the same phase after listed dependencies are met.
- **[Jira]**: Required Jira sub-task tag: AI-623 through AI-628.
- **[Story]**: User story label from `spec.md` where useful.
- All task descriptions include exact file paths.

---

## Phase 1: AI-623 — Implement data_chart utility tool module

**Goal**: Create `data_chart.py` as a utility tool mirroring the existing Mermaid tool structure, with schema, prompt, sanitiser, validator, retry loop, and fenced JSON output.

**Independent test criteria**: `src/retrieval_agent/tools/definitions/utility/data_chart.py` imports cleanly; core helpers can validate/sanitise representative chart payloads; `data_chart_tool` returns fenced `data-chart` JSON on success and a structured error dict on failure.

- [ ] T001 [AI-623] [US1] Create `src/retrieval_agent/tools/definitions/utility/data_chart.py` with module constants, logger, default temperature/max-attempt constants, and placeholder public `data_chart_tool` following the `mermaid_chart.py` module layout.
- [ ] T002 [AI-623] [US1] Define `DataChartSpec`, `ChartSeries`, and `ChartOptions` Pydantic models in `src/retrieval_agent/tools/definitions/utility/data_chart.py` with snake_case fields for chart type, title, data, x_key, series, options, and per-series `axis`.
- [ ] T003 [AI-623] [US1] Add data-chart system prompt and fix prompt constants in `src/retrieval_agent/tools/definitions/utility/data_chart.py` covering chart-type selection, JSON-only output, retry correction, and Mermaid-vs-data-chart routing distinction.
- [ ] T004 [AI-623] [US1] Implement `_sanitize_data_chart(...)` in `src/retrieval_agent/tools/definitions/utility/data_chart.py` to strip code fences, trim string values, coerce safe numeric strings, and preserve invalid numeric placeholders for validator rejection.
- [ ] T005 [AI-623] [US1] Implement `_validate_data_chart(...)` in `src/retrieval_agent/tools/definitions/utility/data_chart.py` for type enum, non-empty data, x_key presence, series key presence, numeric series values, pie row limit, and value_format validation.
- [ ] T006 [AI-623] [US1] Implement `_generate_data_chart(...)` in `src/retrieval_agent/tools/definitions/utility/data_chart.py` using `get_tool_llm_config()`, configured temperature/max_attempts, validation feedback retries, and lower retry temperature matching the Mermaid pattern.
- [ ] T007 [AI-623] [US1] Complete `data_chart_tool` in `src/retrieval_agent/tools/definitions/utility/data_chart.py` with `@tool("data_chart")`, success output fenced as ````data-chart`, and structured error dict on generation failure.

**Checkpoint**: `data_chart.py` exists, imports, and can be unit-tested without registration.

---

## Phase 2: AI-624 — Register data_chart in LRA tool system

**Goal**: Wire `data_chart` into the explicit utility-tool registration path and ship it disabled by default.

**Independent test criteria**: With `enabled: false`, `data_chart` is absent from registry/bound tools/tool guide. With `enabled: true`, registry lookup resolves `data_chart` and routing guidance is available.

- [ ] T008 [AI-624] [US4] Export `data_chart_tool` from `src/retrieval_agent/tools/definitions/utility/__init__.py` next to existing utility tool exports.
- [ ] T009 [AI-624] [US4] Import `data_chart_tool` in `_load_utility_tools` within `src/retrieval_agent/tools/registry/loader.py` near the existing explicit utility imports.
- [ ] T010 [AI-624] [US4] Add enabled-gated `ToolMetadata(id="data_chart", ...)` registration to `_load_utility_tools` in `src/retrieval_agent/tools/registry/loader.py`, mirroring the Mermaid registration block and copying `usage_guidance_for_llm`.
- [ ] T011 [AI-624] [US4] Add a `data_chart` field to `UtilityToolsConfig` in `src/retrieval_agent/core/config.py` using the existing `SingleToolConfig` pattern.
- [ ] T012 [AI-624] [US4] Add a disabled-by-default `data_chart` entry to `configs/tools.yaml` with display_name, description, icon, temperature, max_attempts, usage_guidance_for_llm, and usage_guidance_for_fe.
- [ ] T013 [AI-624] [US2] Refine `configs/tools.yaml` chart guidance so `data_chart` owns numeric/categorical chart requests while `mermaid_chart` owns process, relationship, sequence, flowchart, and structural diagram requests.

**Checkpoint**: Tool registration and feature flag behavior are implemented, with `enabled: false` as the checked-in default.

---

## Phase 3: AI-625 — Integrate cost tracking for data_chart and mermaid_chart

**Goal**: Emit Spec 022 `_cost_entries` for every internal LLM attempt made by both chart tools, including validation-failed retry attempts.

**Independent test criteria**: Invoking either chart tool under active tool-node cost collection produces one cost entry per LLM attempt with provider, model, tool_name, token counts, and USD cost/default source.

- [ ] T014 [AI-625] [US3] Add a small internal usage-extraction helper in `src/retrieval_agent/tools/definitions/utility/data_chart.py` or shared utility scope to normalize `completion.usage.prompt_tokens`, `completion.usage.completion_tokens`, and `completion.usage.total_tokens` into non-negative ints.
- [ ] T015 [AI-625] [US3] Update `src/retrieval_agent/tools/definitions/utility/data_chart.py` generation calls from `chat.completions.create()` to `chat.completions.create_with_completion()` and retain both parsed chart output and raw completion.
- [ ] T016 [AI-625] [US3] Emit `collect_tool_cost_entry(build_cost_entry(...))` from `src/retrieval_agent/tools/definitions/utility/data_chart.py` after each LLM attempt, including attempts whose parsed output later fails validation.
- [ ] T017 [AI-625] [US3] Update `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py` generation calls from `chat.completions.create()` to `chat.completions.create_with_completion()` while preserving Mermaid validation, sanitisation, retry, and fenced output behavior.
- [ ] T018 [AI-625] [US3] Emit `collect_tool_cost_entry(build_cost_entry(...))` from `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py` after each Mermaid LLM attempt, including validation-failed retry attempts.
- [ ] T019 [AI-625] [US3] Add safe cost-computation fallback handling in `src/retrieval_agent/tools/definitions/utility/data_chart.py` and `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py` so cost calculation failures do not fail chart generation.
- [ ] T020 [AI-625] [US3] Verify chart-tool cost entries use `node_name="tool"`, `origin="lra"`, correct `tool_name`, configured model, token counts, `cost_usd`, and `cost_source` in both chart modules.

**Checkpoint**: Both chart tools feed the existing `_cost_entries` flow; no new persistence path is introduced.

---

## Phase 4: AI-626 — Add data_chart unit test coverage

**Goal**: Add focused unit coverage for the new chart tool, its validators/sanitiser/retry behavior, feature flag behavior, and chart cost-entry emission.

**Independent test criteria**: `pytest tests/unit/test_data_chart.py -v` passes without live LLM calls.

- [ ] T021 [P] [AI-626] [US1] Create `tests/unit/test_data_chart.py` with fixture helpers for valid chart payloads covering bar, line, area, pie, scatter, radar, and composed chart types.
- [ ] T022 [P] [AI-626] [US1] Add Pydantic round-trip tests in `tests/unit/test_data_chart.py` for all seven chart types, including composed series with left/right axis values.
- [ ] T023 [P] [AI-626] [US1] Add validator branch tests in `tests/unit/test_data_chart.py` for missing x_key, missing series key, non-numeric values, pie >7 rows, invalid chart type, and invalid value_format.
- [ ] T024 [P] [AI-626] [US1] Add sanitiser tests in `tests/unit/test_data_chart.py` for fenced JSON stripping, whitespace trimming, numeric string coercion, and invalid placeholder preservation/rejection.
- [ ] T025 [AI-626] [US1] Add retry-loop tests in `tests/unit/test_data_chart.py` with a mocked Instructor client proving validation failure triggers a second attempt, max attempts are respected, and retry temperature is lowered.
- [ ] T026 [AI-626] [US3] Add cost-entry tests in `tests/unit/test_data_chart.py` using active tool-cost collection to assert one entry per mocked LLM attempt and inclusion of retry attempts.
- [ ] T027 [AI-626] [US3] Add Mermaid cost-retrofit tests in `tests/unit/test_data_chart.py` or a focused chart-cost test file to assert `mermaid_chart` emits cost entries while preserving fenced Mermaid output.
- [ ] T028 [AI-626] [US4] Add feature-flag/loader tests using existing `tests/unit/test_tool_loader.py` mock patterns to assert `data_chart` is absent when disabled and registered when enabled.

**Checkpoint**: Unit coverage protects chart schema, validation, sanitisation, retries, feature flag behavior, and cost-entry emission.

---

## Phase 5: AI-627 — Add routing goldens for data_chart vs mermaid_chart

**Goal**: Add golden fixtures that define expected chart-tool routing split and wrong-tool regressions.

**Independent test criteria**: Static golden validation passes and the dataset contains positive cases for both tools plus at least two must-not-pick-wrong-tool regression cases.

- [ ] T029 [AI-627] [US1] Create `tests/golden/datasets/data_chart_goldens.yaml` with positive `data_chart` cases for monthly revenue line, quarterly headcount stacked bar, market share pie, price-demand scatter, vendor radar, and revenue/growth composed charts.
- [ ] T030 [AI-627] [US2] Add positive `mermaid_chart` cases to `tests/golden/datasets/data_chart_goldens.yaml` for deployment flow, authentication sequence, and team-role relationship map prompts.
- [ ] T031 [AI-627] [US1] Add wrong-tool regression cases to `tests/golden/datasets/data_chart_goldens.yaml` for CPU usage over time selecting `data_chart` and OAuth flow diagram selecting `mermaid_chart`.
- [ ] T032 [AI-627] [US1] Add or extend static pytest validation in `tests/unit/test_gray_area_goldens.py` or a new golden-specific test file so `tests/golden/datasets/data_chart_goldens.yaml` is schema-checked.
- [ ] T033 [AI-627] [US2] Document the expected executable routing pass-rate target and any manual runner command in `tests/golden/datasets/data_chart_goldens.yaml` comments or the associated test file without changing production code.

**Checkpoint**: Golden dataset exists, validates statically, and captures the data-chart vs Mermaid routing contract.

---

## Phase 6: AI-628 — Extend live AG-UI integration coverage for data_chart

**Goal**: Add opt-in live integration coverage proving `data_chart` can be selected and executed through the real AG-UI agent flow.

**Independent test criteria**: Live AG-UI integration test passes with `data_chart` enabled, event stream non-empty, data-chart tool selected, and fenced JSON parseable.

- [ ] T034 [AI-628] [US1] Extend the tool query map in `tests/integration/test_live_agui.py` with a numeric/comparison prompt for `data_chart` near the existing `mermaid_chart` query.
- [ ] T035 [AI-628] [US1] Add live AG-UI assertions in `tests/integration/test_live_agui.py` that `data_chart` starts and ends successfully, event stream is non-empty, and text content is returned.
- [ ] T036 [AI-628] [US1] Add fenced-output validation in `tests/integration/test_live_agui.py` for a parseable ````data-chart` JSON block when `data_chart` is selected.
- [ ] T037 [AI-628] [US2] Ensure the existing `mermaid_chart` live AG-UI scenario in `tests/integration/test_live_agui.py` remains covered after adding `data_chart`, so structural diagram behavior is still exercised.

**Checkpoint**: Live integration covers both chart tools without requiring frontend rendering verification.

---

## Dependencies & Execution Order

### Jira sub-task dependencies

```text
AI-623 data_chart module
  ├── AI-624 registration + feature flag
  │     ├── AI-627 routing goldens
  │     └── AI-628 live integration
  ├── AI-625 cost tracking retrofit
  │     └── AI-626 cost-entry unit tests
  └── AI-626 schema/validator/sanitiser/retry unit tests
```

### Recommended execution

1. Complete AI-623 first enough for imports and helper-level tests.
2. Complete AI-624 next so feature flag and registry behavior are available.
3. Complete AI-625 before finalizing test assertions that inspect cost entries.
4. Complete AI-626 as implementation stabilizes; tests may be written alongside AI-623/AI-625 if following TDD.
5. Complete AI-627 once routing guidance text is stable.
6. Complete AI-628 last because it depends on registered, enabled, executable data-chart behavior.

### Parallel opportunities

```text
AI-623: T002 models, T003 prompts, T004 sanitiser, T005 validator can proceed in parallel after T001.
AI-624: T008 export, T011 config field, T012 YAML skeleton can proceed in parallel after T001/T002.
AI-626: T021-T024 can proceed in parallel once the model/sanitiser/validator helpers exist.
AI-627: T029-T031 can proceed in parallel after routing schema is agreed in the dataset.
AI-628: T034 query-map update can happen before T035-T036 assertions.
```

---

## Implementation Strategy

### MVP first

1. AI-623 through T007: standalone data-chart tool behavior.
2. AI-624 through T013: disabled-by-default registration.
3. AI-625 through T020: chart cost entries for both tools.

At this point the backend feature is wired but can remain hidden behind `enabled: false`.

### Validation increment

4. AI-626: unit coverage for all local behavior and cost emission.
5. AI-627: golden fixtures and static validation for routing contract.
6. AI-628: live AG-UI coverage with feature flag enabled.

---

## Notes

- No task modifies Jira state.
- No task requires production code changes outside the files listed in `plan.md`.
- Phoenix runtime verification is intentionally not a blocking task here because the plan treats it as a rollout/watch item rather than implementation scope.
- If the team standardizes golden execution before implementation reaches AI-627, keep the same fixture cases and adapt only the runner wiring.
