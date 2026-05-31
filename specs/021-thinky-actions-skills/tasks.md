---
description: "Dependency-ordered task list for Thinky Actions Skills Integration"
---

# Tasks: Thinky Actions Skills Integration

**Feature**: `021-thinky-actions-skills`
**Input**: Design documents from [specs/021-thinky-actions-skills/](./)
**Prerequisites**: [plan.md](./plan.md), [spec.md](./spec.md), [research.md](./research.md), [data-model.md](./data-model.md), [contracts/](./contracts/), [quickstart.md](./quickstart.md)

**Tests**: Included — user explicitly requested tests surfaced as first-class tasks (pytest-httpx, slash parser, finalize gating, golden-suite regression).

**Organization**: Grouped by user story. US1 (free-text / case 3) and US2 (slash / case 2) are both P1 and independently reachable once Phase 2 is complete. US3 is rollout/graceful-degrade. US4 is the security property of the artifact-URL rewrite.

## Format: `[ID] [P?] [Story?] Description`

- **[P]**: parallelisable (different files, no dependency on in-flight work)
- **[Story]**: user-story tag on story-phase tasks (e.g., `[US1]`, `[US2]`)
- Exact file paths in every description

---

## Phase 1: Setup (Shared Infrastructure)

**Purpose**: Dev-dependency check and fixture seed. Nothing here touches product code.

- [ ] T001 Verify `pytest-httpx` is present in [pyproject.toml](../../pyproject.toml) dev-dependencies; add to `[dependency-groups].dev` if missing and run `uv sync`.
- [ ] T002 [P] Create fixture file [tests/fixtures/thinky_catalog_sample.json](../../tests/fixtures/thinky_catalog_sample.json) containing the three live skills (`html-presentation`, `html-landing-pages`, `powerpoint-deck`) exactly as shaped in [contracts/thinky_actions_api.md](./contracts/thinky_actions_api.md) `GET /api/v1/skills` example.
- [ ] T003 [P] Append a disabled-by-default `thinky_actions:` block stub to [configs/infra.yaml](../../configs/infra.yaml) so the Pydantic loader in a later task has a landing spot (full population in T015).

**Checkpoint**: Dev tooling in place, fixture available to foundational tests.

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: All shared machinery needed by both US1 and US2. No user story work may begin until this phase is complete.

**⚠️ CRITICAL**: Every task below either defines types, wires a configuration surface, or adds a non-graph subsystem. Graph-touching work starts in Phase 3.

### Config & models

- [ ] T004 Add `ThinkyActionsSettings` to [src/retrieval_agent/core/config.py](../../src/retrieval_agent/core/config.py) matching the table in [contracts/config_and_state.md](./contracts/config_and_state.md). Includes startup validator: when `enabled=True`, `proxy_secret` must be non-empty (raise Pydantic `ValidationError`).
- [ ] T005 [P] Create [src/retrieval_agent/core/thinky_models.py](../../src/retrieval_agent/core/thinky_models.py) with Pydantic v2 models: `SkillDescriptor`, `Artifact`, `ActionResult`, `ExecuteLRARequest`, plus `Literal` types for `status` and `error_code`. Field shapes per [data-model.md](./data-model.md).
- [ ] T006 [P] Modify [configs/tools.yaml](../../configs/tools.yaml) to add overrides block for the three live Thinky skill ids (`max_result_chars: 0`, `zero_cost: true`), per [contracts/config_and_state.md](./contracts/config_and_state.md).
- [ ] T007 [P] Extend [src/retrieval_agent/graph/state.py](../../src/retrieval_agent/graph/state.py) `RetrievalState` with `was_skill_dispatch: bool` and `skill_dispatch_request: dict[str, Any] | None` fields. DO NOT add to `PublicState`. Ensure `.get("was_skill_dispatch", False)` is safe for old checkpoints.

### HTTP client

- [ ] T008 Create [src/retrieval_agent/core/thinky_actions_client.py](../../src/retrieval_agent/core/thinky_actions_client.py) mirroring the `KnowledgeBaseClient` pattern in [src/retrieval_agent/core/http_client.py](../../src/retrieval_agent/core/http_client.py). Async `list_skills() -> list[SkillDescriptor]` and `execute_lra(...) -> ActionResult`. Auth headers per [contracts/thinky_actions_api.md](./contracts/thinky_actions_api.md). Reuse `_request_with_retry` with `max_5xx_retries=0`; one retry on `httpx.ConnectError`/`ConnectTimeout`; circuit-breaker body fragment `"circuit breaker is open"` → fail-fast. MUST NEVER send `X-Thinky-Model-Override`.
- [ ] T009 [P] Create [tests/unit/test_thinky_actions_client.py](../../tests/unit/test_thinky_actions_client.py) with `pytest-httpx`. Cover: (a) all four required headers present on both endpoints; (b) `X-Thinky-Model-Override` never sent; (c) one retry on `ConnectError` then give up; (d) zero retries on 500/502/503 (non-circuit); (e) fail-fast on 503 with `"circuit breaker is open"` body; (f) 4xx permanent; (g) oversize `conversation_history` truncated to ≤20 messages / ≤100 KB before wire; (h) `action_run_id` omitted from wire payload when `None`.

### Tool loader

- [ ] T010 Create [src/retrieval_agent/tools/registry/thinky_loader.py](../../src/retrieval_agent/tools/registry/thinky_loader.py). Factory function `build_tools(catalog: list[SkillDescriptor], client: ThinkyActionsClient, settings: ThinkyActionsSettings) -> list[BaseTool]`. Each tool's `args_schema` built via `pydantic.create_model()` on `descriptor.parameters`. `_arun` calls `client.execute_lra(...)`, applies the artifact-URL rewrite (see [contracts/lra_tool_wrapper.md](./contracts/lra_tool_wrapper.md) "URL rewrite rule (MUST)"), returns the success or failure JSON envelope as a string. NEVER raises. **Missing-brief guard**: if `prompt` is empty or whitespace-only, short-circuit before any outbound call and return a failure envelope with `error_code: "missing_brief"` and a user-friendly `error` string (e.g., `"Please add a brief after /create-deck — e.g. '/create-deck a three-slide summary of our Q4 findings'."`).
- [ ] T011 [P] Create [tests/unit/test_thinky_loader.py](../../tests/unit/test_thinky_loader.py). Cover: (a) fixture → 3 `BaseTool` instances with correct `name`/`description`/`args_schema`; (b) `_arun` success envelope contains rewritten URL `/api/thinky-artifacts/{cid}/{file}`; (c) `_arun` never raises on upstream failure — returns failure envelope with correct `error_code` for each taxonomy entry; (d) artifact missing on `status=success` → emits `malformed_upstream` and discards URL; (e) budget_ms defaults to `min(int(expected_latency_ms * 1.5), 120_000)`; (f) `conversation_history` conversion uses `convert_to_openai_messages`; (g) empty or whitespace-only `prompt` → short-circuits to `missing_brief` failure envelope with no outbound HTTP call (verify via `pytest-httpx` that zero requests were made); (h) outbound body's `conversation_id` equals the LangGraph `thread_id` from the active config (covers FR-009).

### Catalog cache + registry

- [ ] T012 Create [src/retrieval_agent/core/thinky_catalog.py](../../src/retrieval_agent/core/thinky_catalog.py) mirroring the refresh pattern in [src/retrieval_agent/core/instance_metadata.py](../../src/retrieval_agent/core/instance_metadata.py). Boot fetch (blocking, single attempt); background asyncio refresh task at `catalog_ttl_seconds`; diff-driven updates (new → add, removed → drop, changed `parameters` → rebuild). On bootstrap failure: log warning, register zero tools, keep retrying in background.
- [ ] T013 [P] Create [tests/unit/test_thinky_catalog.py](../../tests/unit/test_thinky_catalog.py). Cover: (a) bootstrap success → tools available; (b) bootstrap failure → zero tools, warning logged, refresh task scheduled; (c) refresh diff adds / removes / rebuilds; (d) refresh never crashes the background task on transient failure.
- [ ] T014 Modify [src/retrieval_agent/tools/registry/registry.py](../../src/retrieval_agent/tools/registry/registry.py) to expose `register_dynamic(tool: BaseTool)`, `unregister_dynamic(tool_id: str)`, and `is_zero_cost(tool_id: str) -> bool` (reads the `zero_cost` flag injected by the loader at registration time; defaults to `False` for unknown ids). Public listing (`GET /api/glass-box/tools`) MUST merge dynamic tools when present. The `is_zero_cost` method is the source consumed by [retrieval_graph.py](../../src/retrieval_agent/graph/retrieval_graph.py) `_count_productive_rounds` in T023.

### Wiring

- [ ] T015 Populate [configs/infra.yaml](../../configs/infra.yaml) `thinky_actions` block with all keys from [contracts/config_and_state.md](./contracts/config_and_state.md) (defaults: disabled, cluster URL, timeouts, TTL, proxy prefix).
- [ ] T016 Wire `ThinkyActionsClient` and `ThinkyCatalog` singletons into [src/retrieval_agent/graph/context.py](../../src/retrieval_agent/graph/context.py) `AppContext` (DI surface). Nil when `ENABLED=false`.
- [ ] T017 Modify [src/retrieval_agent/api/dependencies.py](../../src/retrieval_agent/api/dependencies.py) lifespan: when `ENABLED=true`, boot the catalog (single blocking attempt with short timeout), start the refresh task. On bootstrap failure: log warning, continue booting, refresh task still runs.
- [ ] T018 Modify [src/retrieval_agent/api/routes/tools.py](../../src/retrieval_agent/api/routes/tools.py) to merge Thinky tools into the responses for `GET /api/glass-box/tools`, `GET /api/glass-box/tools/agui`, and `GET /copilot/tools` when `ENABLED=true`. No change in schema; the new entries are just additional items in the existing lists.
- [ ] T019 [P] Create [tests/unit/test_config_and_state.py](../../tests/unit/test_config_and_state.py). Cover: (a) `ENABLED=true` + empty `PROXY_SECRET` → Pydantic `ValidationError` at startup; (b) `ENABLED=false` does not require secret; (c) default values match the table in [contracts/config_and_state.md](./contracts/config_and_state.md); (d) `was_skill_dispatch` defaults to `False` when absent from state.
- [ ] T020 [P] Extend [tests/unit/test_thinky_loader.py](../../tests/unit/test_thinky_loader.py) (or add sibling test) verifying that loader-produced tools carry `max_result_chars=0` and `zero_cost=True` by default, and that explicit entries in [configs/tools.yaml](../../configs/tools.yaml) override the loader defaults.

**Checkpoint**: All foundational machinery exists and is unit-tested. The feature is still invisible at runtime (flag off by default). Graph-facing work starts now.

---

## Phase 3: User Story 1 — Free-text skill invocation (Priority: P1) 🎯 MVP

**Goal**: With the flag on, a user's plain-language request ("build me a deck about Q4") causes the agent LLM to select and invoke a published skill via native tool-calling; the resulting artifact link reaches the user inside the chat.

**Independent Test**: With `THINKY_ACTIONS__ENABLED=true`, a dockerized thinky-actions service available, and no slash command in the user turn, a free-text query that names a known artifact type produces a `ToolMessage` whose content carries a GBBE-relative artifact URL. Verified by `tests/integration/test_thinky_case3.py` (opt-in, requires the compose stack).

### Implementation for User Story 1

- [ ] T021 [US1] Modify [src/retrieval_agent/graph/nodes/agent.py](../../src/retrieval_agent/graph/nodes/agent.py) `bind_tools(...)` call site to include Thinky tools from `AppContext.thinky_catalog.current_tools()` when `ENABLED=true`. No behaviour change when flag is off. Thinky tool descriptions (≤140 chars) are concatenated with AKB tool descriptions; verify prompt-budget heuristics still pass (the 3 live skills add ~420 chars total).
- [ ] T022 [P] [US1] Create [tests/unit/test_agent_bind_tools_thinky.py](../../tests/unit/test_agent_bind_tools_thinky.py). Cover: (a) Thinky tools present in `bind_tools` args when enabled; (b) absent when disabled; (c) tool-call with a known Thinky skill id routes to the loader-produced `BaseTool` (not any AKB tool).
- [ ] T023 [US1] Verify that the `zero_cost_tools` lookup in [src/retrieval_agent/graph/retrieval_graph.py](../../src/retrieval_agent/graph/retrieval_graph.py) `_count_productive_rounds()` honours Thinky tool ids. If the current implementation reads from a fixed list, switch to a source that includes runtime-registered Thinky tools (e.g., the registry's `is_zero_cost(tool_id)` method).
- [ ] T024 [P] [US1] Create [tests/integration/test_thinky_case3.py](../../tests/integration/test_thinky_case3.py) (pytest marker `@pytest.mark.integration`, opt-in via `RUN_THINKY_INTEGRATION=1`). Drives a free-text query through the graph with the dockerized thinky-actions compose stack up. Use a query that does not require AKB retrieval (e.g., "Create a three-slide HTML deck about Thinky Actions integration" — self-contained, no KB lookup needed). Asserts: artifact URL begins with `/api/thinky-artifacts/`; the Thinky skill tool was invoked exactly once (count tool calls, not `tool_rounds`); no `/artifacts/` raw path appears anywhere in the emitted messages or AG-UI events.

**Checkpoint**: US1 end-to-end works. The graph picks a Thinky tool, calls it, rewrites the URL, and surfaces the artifact. MVP reachable from here.

---

## Phase 4: User Story 2 — Slash-command invocation (Priority: P1)

**Goal**: With the flag on, a user message beginning with `/<slash-command>` is parsed in `route_entry` and dispatched directly to the matching skill; agent LLM not consulted for skill selection; finalize does not run judge / preference extraction / online-eval for this turn.

**Independent Test**: With `THINKY_ACTIONS__ENABLED=true`, a message starting with a known slash command produces the same artifact-URL shape as US1 but with zero gate/agent LLM calls observed in Phoenix traces. Verified by `tests/integration/test_thinky_case2.py` (opt-in).

### Implementation for User Story 2

- [ ] T025 [US2] Add slash detection to [src/retrieval_agent/graph/retrieval_graph.py](../../src/retrieval_agent/graph/retrieval_graph.py) `route_entry`. Rules: trim whitespace; if first token begins with `/`, match against `AppContext.thinky_catalog.slash_index`. On match, set `state["skill_dispatch_request"] = {"skill_id": ..., "prompt": <trailing text>, "params": None}` and return `"skill_dispatch"`. On no match (unknown `/token`): trigger a one-off catalog refresh; still no match → **strip the leading slash token** and mutate the user turn so the agent sees the remainder as free text, then fall through to existing routing (per spec FR-007). When `ENABLED=false`, skip parsing entirely.
- [ ] T026 [P] [US2] Create [tests/unit/test_slash_parser.py](../../tests/unit/test_slash_parser.py). Cover: (a) `"/create-deck about Q4"` → dispatch with prompt `"about Q4"`; (b) `"/create-deck"` alone → dispatch with empty prompt (downstream wrapper surfaces a friendly `missing_brief` failure envelope per T010); (c) `"   /create-deck  foo"` → whitespace trimmed, dispatch with prompt `"foo"`; (d) `"/unknown-cmd rest of text"` → one-off catalog refresh triggered; still unknown → leading slash token stripped, the user turn becomes `"unknown-cmd rest of text"`, routing continues through the normal gate → agent entry path; (e) `"I was thinking /create-deck"` → NOT a slash invocation (slash not at position 0 after trim); (f) `ENABLED=false` → parsing skipped even for known slashes; (g) `"/create-deck"` with trailing whitespace only → treated same as (b) (empty prompt).
- [ ] T027 [US2] Create [src/retrieval_agent/graph/nodes/skill_dispatch.py](../../src/retrieval_agent/graph/nodes/skill_dispatch.py). Reads `state["skill_dispatch_request"]`, resolves the matching `BaseTool` from the registry, invokes `_arun(prompt=..., **params)`, appends the returned `ToolMessage` to `state.messages`, sets `state["was_skill_dispatch"] = True`, clears `state["skill_dispatch_request"] = None`. On missing tool (catalog regression): emit a failure-envelope `ToolMessage` with `error_code=upstream_404_skill` and set the flag.
- [ ] T028 [P] [US2] Create [tests/unit/test_skill_dispatch_node.py](../../tests/unit/test_skill_dispatch_node.py). Cover: (a) node invokes the right tool and appends a `ToolMessage`; (b) `was_skill_dispatch=True` after execution; (c) agent LLM not called (mock verifies `agent_node` was not entered); (d) missing tool id produces the documented failure envelope.
- [ ] T029 [US2] Wire `skill_dispatch` into the graph in [src/retrieval_agent/graph/retrieval_graph.py](../../src/retrieval_agent/graph/retrieval_graph.py): add node registration; add conditional edge from `route_entry` (`"skill_dispatch"` → `skill_dispatch`); add direct edge `skill_dispatch → finalize`. No other topology changes.
- [ ] T030 [US2] Modify [src/retrieval_agent/graph/nodes/finalize.py](../../src/retrieval_agent/graph/nodes/finalize.py) to gate both `extract_preference_signals()` (around line 891–914) and the online-eval dispatch on `not state.get("was_skill_dispatch", False)`. Judge is already auto-gated by empty `final_answer`; no change needed there, but add a defensive guard that short-circuits judge when the flag is set.
- [ ] T031 [P] [US2] Create [tests/unit/test_finalize_gating.py](../../tests/unit/test_finalize_gating.py). Cover: (a) flag `True` → `extract_preference_signals()` not called; (b) flag `True` → online-eval factory not invoked; (c) flag `True` → judge skipped; (d) flag `False` → all three run as before (regression guard).
- [ ] T032 [P] [US2] Create [tests/integration/test_thinky_case2.py](../../tests/integration/test_thinky_case2.py) (opt-in). Drives a `/create-presentation ...` message through the graph with the compose stack up. Asserts: artifact URL begins with `/api/thinky-artifacts/`; `tool_rounds == 1`; no gate/agent LLM spans in the trace for this turn; finalize's `judge_skip_reason == "no_final_answer"` or `"skill_dispatch"` (accept either — both are correct).

**Checkpoint**: US2 end-to-end works. Judge / prefs / online-eval are all quiet on slash-dispatch turns.

---

## Phase 5: User Story 3 — Operator rollout & graceful degradation (Priority: P2)

**Goal**: Flag-off is zero-risk; flag-on with the skills service unreachable still boots LRA healthily and keeps retrying in the background; catalog changes propagate without restart.

**Independent Test**: (a) Regression baseline with flag off equals current `main`. (b) Startup with skills service unreachable logs a warning, boots LRA, schedules refresh. (c) Removing a skill from the live catalog causes LRA to drop that tool within one TTL.

### Implementation for User Story 3

- [ ] T033 [US3] Create [tests/unit/test_feature_flag_disabled.py](../../tests/unit/test_feature_flag_disabled.py). Covers: (a) `ENABLED=false` → `ThinkyCatalog` not constructed; (b) refresh task not scheduled; (c) `bind_tools` receives no Thinky tools; (d) `route_entry` does not parse slash commands; (e) `/api/glass-box/tools` unchanged vs baseline snapshot.
- [ ] T034 [P] [US3] Create [tests/unit/test_catalog_bootstrap_failure.py](../../tests/unit/test_catalog_bootstrap_failure.py). Covers: (a) `list_skills()` raising `ConnectError` at startup → LRA lifespan completes without raising; (b) warning log emitted with `thinky_actions_catalog_fetch_failed`; (c) refresh task scheduled despite failure; (d) second attempt after TTL succeeds → tools become available.
- [ ] T035 [P] [US3] Create [tests/unit/test_catalog_refresh_diff.py](../../tests/unit/test_catalog_refresh_diff.py). Covers: (a) skill added between refreshes → registered; (b) skill removed → unregistered; (c) same skill with changed `parameters` schema → `BaseTool` rebuilt; (d) tool list exposed via `/api/glass-box/tools` matches the diff at each step.
- [ ] T036 [US3] Run `make golden-suite` with `THINKY_ACTIONS__ENABLED=false` and verify zero regression vs the current baseline. Record the golden-suite diff summary in a comment inside [tests/integration/test_thinky_case3.py](../../tests/integration/test_thinky_case3.py) for reviewer reference (completion criterion: suite output shows zero failures / zero new skipped tests attributable to this branch).

**Checkpoint**: Rollout safety proven. Feature is deployable with the flag off.

---

## Phase 6: User Story 4 — Artifact delivery (Priority: P2)

**Goal**: The artifact-URL rewrite is correct and no internal URL or shared secret ever reaches the FE.

**Independent Test**: All artifact-bearing messages the FE receives point at the GBBE-relative proxy path. No ToolMessage content, no AG-UI event, and no log line exposes the secret value.

### Implementation for User Story 4

- [ ] T037 [US4] Create [tests/unit/test_artifact_url_rewrite.py](../../tests/unit/test_artifact_url_rewrite.py). Covers: (a) canonical input `/artifacts/abc/deck.pptx` → `/api/thinky-artifacts/abc/deck.pptx`; (b) path with query string `/artifacts/abc/deck.pptx?x=1` → still rewritten with query preserved; (c) non-matching path `https://malicious.example/...` → emits `malformed_upstream` failure envelope, discards URL; (d) double-rewrite is a no-op (path already starts with `/api/thinky-artifacts/`); (e) `artifact_proxy_prefix` override in settings is honoured.
- [ ] T038 [P] [US4] Create [tests/unit/test_no_secret_leak.py](../../tests/unit/test_no_secret_leak.py). Configures a distinctive secret (e.g., `UUID-MARKER-123`), runs one success and one failure path end-to-end against a mocked server, scans the emitted `ToolMessage.content` and any structured log lines for the marker — must never appear.
- [ ] T039 [US4] Amend the observability log record in [src/retrieval_agent/core/thinky_actions_client.py](../../src/retrieval_agent/core/thinky_actions_client.py) (if not already clean from T008) to exclude headers and bodies from any stringified error. Verify with [tests/unit/test_no_secret_leak.py](../../tests/unit/test_no_secret_leak.py).

**Checkpoint**: Security property of the URL handoff verified by explicit test.

---

## Phase 7: Polish & Cross-Cutting

**Purpose**: Documentation, smoke validation, minor cleanup.

- [ ] T040 [P] Add a one-paragraph section to [CLAUDE.md](../../CLAUDE.md) manually-maintained area (not the auto-managed block) pointing readers at [specs/021-thinky-actions-skills/](.) for the integration's contracts.
- [ ] T041 [P] Add observability assertion to any existing integration test that exercises a Thinky call: every outbound call produces a structured log record containing `operation`, `skill`, `status`, `correlation_id`, `latency_ms` (per [contracts/config_and_state.md](./contracts/config_and_state.md) "Observability hooks").
- [ ] T042 Run the full quickstart (all 9 steps of [quickstart.md](./quickstart.md)) locally against the docker-compose stack; fix any step that does not work exactly as documented.
- [ ] T043 [P] Cross-check that every spec Success Criterion SC-001 … SC-010 from [spec.md](./spec.md) is covered by at least one task above; file a follow-up issue for any gap (there should be none — this is a verification step).

**Checkpoint**: Feature ready for PR.

---

## Dependencies & Execution Order

### Phase dependencies

- **Phase 1 Setup (T001–T003)**: no dependencies.
- **Phase 2 Foundational (T004–T020)**: depends on Phase 1. **Blocks all user stories.**
- **Phase 3 US1 (T021–T024)**: depends on Phase 2. Independent of US2/US3/US4 — can land alone as an MVP.
- **Phase 4 US2 (T025–T032)**: depends on Phase 2. Independent of US1/US3/US4 — can also land alone.
- **Phase 5 US3 (T033–T036)**: depends on Phase 2 for T033–T035; T036 needs a stable non-Thinky codebase and ideally one of US1/US2 merged so golden-suite regression is meaningful.
- **Phase 6 US4 (T037–T039)**: depends on Phase 2 (T010–T011 specifically — the URL rewrite lives in the loader).
- **Phase 7 Polish (T040–T043)**: depends on at least one of US1/US2 landed.

### Within Phase 2 (fine-grained)

```
T004 (config)            ──┐
T005 (models)      [P]     ├─► T008 (client) ──► T009 [P]  (client test)
                           │
T006 (tools.yaml)  [P] ────┤
T007 (state)       [P] ────┤
                           │
T008 ──► T010 (loader) ──► T011 [P] (loader test), T020 [P] (loader default override test)
T010 ──► T012 (catalog) ──► T013 [P] (catalog test)
T012 ──► T014 (registry) ──► T016 (AppContext) ──► T017 (lifespan)
                                            └──► T018 (/tools route)
T015 (infra.yaml)    ── independent, any time after T004
T019 [P] (config/state test) — after T004 and T007
```

### Within user-story phases

- **US1**: T021 → T023 in sequence (both touch `retrieval_graph.py`-adjacent state and `agent.py`); T022 [P] and T024 [P] parallelisable.
- **US2**: T025 → T029 (graph wiring depends on slash parser + dispatch node existing); T027 → T028 [P]; T030 and T031 in sequence; T026 [P] and T032 [P] parallelisable.
- **US3**: T033–T035 are three independent test files, all [P]; T036 is the last gate.
- **US4**: T037 → T039 sequential (log hygiene may need a minor code tweak); T038 [P].

---

## Parallel Execution Examples

### Setup (Phase 1)

```
T002 (fixture) and T003 (infra.yaml stub) in parallel.
```

### Foundational (Phase 2) — maximum parallelism after T004

```
Day 1:   T004 (blocks).
Day 2:   T005, T006, T007 all parallel. T008 starts once T005 is up.
Day 3:   T009, T010 in parallel. T011, T012 parallel.
Day 4:   T013, T014, T015 in parallel. T016, T017 sequential.
Day 5:   T018, T019, T020 in parallel.
```

### Stories (Phase 3 and Phase 4) — can run in parallel across two developers

```
Dev A takes US1 (T021–T024).
Dev B takes US2 (T025–T032).
Both reach MVP independently; rebase conflicts only in retrieval_graph.py (expected, small).
```

---

## Implementation Strategy

### MVP (US1 alone)

1. Complete Phase 1 (T001–T003).
2. Complete Phase 2 (T004–T020).
3. Complete Phase 3 US1 (T021–T024).
4. **Stop and validate**: run quickstart steps 1–5, confirm case 3 free-text flow works end-to-end against the local compose stack.
5. Ship behind flag; enable in dev.

### Add US2 (slash-command dispatch)

6. Complete Phase 4 US2 (T025–T032).
7. Validate with quickstart step 6.
8. Ship.

### Harden (US3 + US4)

9. Complete Phase 5 US3 (T033–T036) — rollout safety and graceful degradation.
10. Complete Phase 6 US4 (T037–T039) — artifact-URL security property.

### Polish

11. Complete Phase 7 (T040–T043).
12. Submit PR.

### Parallel-team variant

With two developers post-Phase 2:

- Dev A runs US1 → US4 in sequence (URL rewrite is in the tool loader, tightly coupled to US1's path).
- Dev B runs US2 → US3 in sequence (slash parser + graceful degradation share testing surface).
- Merge order: US1 first (smaller graph diff), then US2 (additive), then US3/US4 tests.

---

## Notes

- `[P]` = different file, no in-flight dependency. Most test tasks are `[P]` because they live in distinct files.
- Every task lists its target file path. No "add error handling" style vagueness.
- Tests are listed as explicit tasks (per user request). Order within a story is test-before-implementation-where-trivial, but since several implementation files are short, tests can also be written alongside — use judgement.
- Do **not** add tasks for the three deferred items (OTel stitching to Phoenix, `needs_input` resumption, GBBE artifact proxy route); they are explicitly out of scope per [spec.md](./spec.md).
- Stop at any checkpoint and validate. US1 alone is a shippable MVP.
