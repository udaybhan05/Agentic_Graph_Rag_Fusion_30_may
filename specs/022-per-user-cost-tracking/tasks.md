# Tasks: Per-User Cost Tracking & Role-Based Budgets

**Input**: Design documents from `/specs/022-per-user-cost-tracking/`  
**Prerequisites**: plan.md, spec.md, research.md, data-model.md, contracts/

**Organization**: Tasks are grouped by user story to enable independent implementation and testing of each story.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies)
- **[Story]**: Which user story this task belongs to (e.g., US1, US2, US3)
- Include exact file paths in descriptions

---

## Phase 1: Setup (Shared Infrastructure)

**Purpose**: Configuration, state field, and shared types needed by all user stories

- [x] T001 [P] Create budget configuration file configs/budgets.yaml with role-based limits (analyst: 50, manager: 200, admin: null/unlimited, default: 25) per research.md §7
- [x] T002 [P] Add `BudgetsConfig` and `RoleBudgetConfig` Pydantic models to src/retrieval_agent/core/config.py with `budgets` field on `Settings` class, plus `get_budgets_config()` accessor (pattern: match existing `get_generation_config()`)
- [x] T003 [P] Add `_cost_entries: Annotated[list[dict], accumulate_cost_entries]` field and `accumulate_cost_entries` reducer to `RetrievalState` in src/retrieval_agent/graph/state.py (pattern: match `accumulate_tool_output_meta`). Also add `total_cost_usd: float` field to the `ExecutionMeta` TypedDict in the same file so downstream tasks (T013, T022) can populate and extend it.
- [x] T004 [P] Create cost calculation helper function `compute_llm_cost(model: str, input_tokens: int, output_tokens: int) -> tuple[float, str]` in a new module src/retrieval_agent/graph/cost_tracking.py — wraps `litellm.completion_cost()` with error handling, returns `(cost_usd, cost_source)` where `cost_source` is `"computed"` or `"zero_fallback"` on error. Log warning on unknown model pricing.

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: Postgres persistence layer that MUST be complete before cost recording or budget queries work

**CRITICAL**: No user story work can begin until this phase is complete

- [x] T005 Create src/retrieval_agent/api/cost_persistence.py with: (a) `_COST_RECORDS_DDL` constant per research.md §6 DDL (BIGSERIAL PK, span_id, user_id, thread_id, created_at, provider, model, node_name, tool_name, input_tokens, output_tokens, cost_usd NUMERIC(12,6), cost_source; three indexes), (b) `_ensure_cost_records_table()` async function matching `_ensure_metadata_table()` pattern in metadata_pool.py, (c) `insert_cost_records(entries, span_id, user_id, thread_id)` async function using batch INSERT via `execute_metadata()`, (d) `query_monthly_spend(user_id, month)` async function returning per-provider-model breakdown via the aggregation SQL from data-model.md
- [x] T006 Add call to `_ensure_cost_records_table()` inside `open_metadata_pool()` in src/retrieval_agent/api/metadata_pool.py, immediately after the existing `_ensure_metadata_table()` call — follows same try/except pattern with warning log on failure

**Checkpoint**: Postgres infrastructure ready — cost_records table bootstraps on startup, insert + query functions available

---

## Phase 3: User Story 1 — Cost Recording per Request (Priority: P1) MVP

**Goal**: Every agent execution records per-invocation USD cost data, broken down by LLM model and Perplexity call, persisted to Postgres and emitted as Phoenix span attributes.

**Independent Test**: Send a multi-tool query as a known user. Verify persisted cost records contain per-model LLM cost breakdowns and per-call Perplexity costs summing to a non-zero total. Check Phoenix span for `execution.total_cost_usd`.

### Implementation for User Story 1

- [x] T007 [P] [US1] Instrument conversational gate node in src/retrieval_agent/graph/nodes/conversational_gate.py: after the Instructor LLM call completes, compute cost via `compute_llm_cost()` from the response's token usage (model name from config, tokens from response metadata), build a CostEntry dict `{provider, model, node_name: "gate", tool_name: None, input_tokens, output_tokens, cost_usd, cost_source}`, and include it in the node's return dict as `_cost_entries: [entry]`
- [x] T008 [P] [US1] Instrument agent node in src/retrieval_agent/graph/nodes/agent.py: after the LLM call produces an `AIMessage`, extract model name from `response_metadata["model_name"]` and token counts from `usage_metadata`, compute cost via `compute_llm_cost()`, build CostEntry dict with `node_name: "agent"`, and include in the return dict as `_cost_entries: [entry]`
- [x] T009 [P] [US1] Instrument direct_response node in src/retrieval_agent/graph/nodes/direct_response.py: after the LLM call, compute cost from response token usage via `compute_llm_cost()`, build CostEntry dict with `node_name: "direct_response"`, include in return dict as `_cost_entries: [entry]`
- [x] T010 [P] [US1] Extend judge node in src/retrieval_agent/graph/nodes/judge.py: add `cost_usd` and `cost_source` to the `judge_usage` dict that the judge function returns (computed from `model_used`, `input_tokens`, `output_tokens` via `compute_llm_cost()`). No state write here — finalize reads `judge_usage` after reconciliation.
- [x] T011 [P] [US1] Modify Perplexity tool factory in src/retrieval_agent/tools/definitions/web_search/_perplexity_factory.py: in `_invoke()`, after `client.complete_stream()` returns the result dict and before `format_perplexity_output()`, extract `usage` dict from result. Try `usage.get("cost", {}).get("total_cost")` for direct API cost; fall back to `compute_llm_cost(f"perplexity/{model}", usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0))`. Emit cost data via `adispatch_custom_event("cost_entry", {provider: "perplexity", model, node_name: "tool", tool_name: name, input_tokens, output_tokens, cost_usd, cost_source})`.
- [x] T012 [US1] Extend tool_node in src/retrieval_agent/graph/nodes/tool_node.py: add listener for `"cost_entry"` custom events during tool execution (alongside existing `tool_call_progress` handling). Collect emitted cost entries into a local list during tool batch execution. Merge collected entries into the node's return dict as `_cost_entries: collected_entries`. This propagates Perplexity (and future AKB) tool costs into graph state.
- [x] T013 [US1] Extend finalize node in src/retrieval_agent/graph/nodes/finalize.py: (a) Read `state["_cost_entries"]` accumulated from gate/agent/direct_response/tools. (b) After judge reconciliation (lines 761-804), if judge ran successfully, build a judge CostEntry from `judge_usage` dict (which now includes `cost_usd` and `cost_source` from T010) and append to the entries list. (c) Compute `total_cost_usd = sum(e["cost_usd"] for e in entries)`. (d) Build `cost_breakdown` JSON list of `{provider, model, node_name, cost_usd}` dicts. (e) Add to `add_node_attributes()` call: `"execution.total_cost_usd": total_cost_usd`, `"execution.cost_breakdown": json.dumps(cost_breakdown)`, `"execution.cost_entry_count": len(entries)`. (f) Fire `asyncio.create_task(insert_cost_records(entries, span_id=span_id, user_id=user_id, thread_id=thread_id))` where span_id, user_id, thread_id are extracted from config/state (span_id already captured before graph.ainvoke, user_id from state user_context, thread_id from config.configurable.thread_id). (g) Populate `execution_meta["total_cost_usd"] = total_cost_usd` (field defined in T003).

**Checkpoint**: Cost recording is fully functional. Every request produces cost_records rows and Phoenix span attributes. Budget API (Phase 4) can now consume this data.

---

## Phase 4: User Story 2 + 3 — Budget Status API & Role-Based Configuration (Priority: P2)

**Goal**: Budget status endpoint at `/api/glass-box/budget` returns per-user monthly spend vs. role-based budget limit. Budget limits configured per role in YAML.

**Independent Test**: Seed cost_records for a test user. Call `GET /api/glass-box/budget?user_id=test-user&role=analyst`. Verify response contains correct monthly totals, per-model breakdowns, budget limit of $50 (from config), and correct remaining balance.

**Dependencies**: Requires Phase 2 (Postgres) and Phase 3 US1 (cost recording) to produce meaningful data. Config (T001, T002) from Phase 1 provides budget limits.

### Implementation for User Story 2 + 3

- [x] T014 [P] [US2] Add `BudgetStatusResponse` and `ModelCostBreakdown` Pydantic response models to src/retrieval_agent/api/models.py per the contract in contracts/budget-status.yaml — fields: user_id, role, month, spent_usd, budget_usd (nullable), remaining_usd (nullable), budget_utilization_pct (nullable), breakdown list
- [x] T015 [P] [US2] Add budget resolution helper `resolve_budget_for_role(role: str) -> float | None` to src/retrieval_agent/graph/cost_tracking.py — reads `get_budgets_config()`, looks up role in `roles` dict, falls back to `default_monthly_limit_usd`, returns None for unlimited
- [x] T016 [US2] Create src/retrieval_agent/api/routes/budget.py with `GET /api/glass-box/budget` endpoint: query params `user_id` (required), `role` (required), `month` (optional, YYYY-MM, defaults to current UTC month). Calls `query_monthly_spend()` from cost_persistence.py for spend data, `resolve_budget_for_role()` for budget limit. Computes remaining = budget - spent (None if unlimited). Returns `BudgetStatusResponse`. Returns 503 with graceful message if Postgres is unavailable. Validates month format (400 on invalid).
- [x] T017 [US2] Mount budget router in src/retrieval_agent/api/router.py: import `budget_router` from routes/budget.py, add `include_router(budget_router)` following existing glass-box route mounting pattern (prefix `/api/glass-box`, tags)

**Checkpoint**: Budget status API fully functional. Users can query their monthly spend and see role-based budget limits.

---

## Phase 5: Analytics Extension (Priority: P2)

**Goal**: Platform-wide cost aggregates in the existing admin analytics endpoint.

**Independent Test**: With cost_records in Postgres, call `GET /api/internal/analytics?hours=24` with proxy secret. Verify response includes `total_cost_usd`, `cost_by_provider`, `cost_by_model` arrays, and `cost_usd` in timeline buckets.

**Dependencies**: Requires Phase 2 (Postgres + cost_records table).

- [x] T018 Add cost CTE to the analytics SQL query in src/retrieval_agent/api/routes/analytics.py: new `cost_summary` CTE aggregating from `cost_records` table within the same time window (`hours` param). Compute `total_cost_usd`, `avg_cost_per_request_usd`, `cost_tracked_requests`. Add `cost_by_provider` CTE (GROUP BY provider) and `cost_by_model` CTE (top 10 by cost). Extend timeline CTE to include `cost_usd` per bucket by LEFT JOINing cost_records on `created_at` within bucket range.
- [x] T019 Extend analytics response models in src/retrieval_agent/api/routes/analytics.py: add `total_cost_usd`, `avg_cost_per_request_usd`, `cost_tracked_requests` to `AnalyticsSummary`. Add `cost_by_provider` and `cost_by_model` lists (each item: label, cost_usd, invocation_count, pct_of_total) to the response. Add `cost_usd` field to `AnalyticsTimelinePoint`. Ensure new fields default to 0/empty so the endpoint works even when cost_records table is empty or Postgres is unavailable.

**Checkpoint**: Admin dashboards can now display platform-wide cost trends and breakdowns.

---

## Phase 6: Polish & Cross-Cutting Concerns

**Purpose**: Edge case handling, graceful degradation, and validation

- [x] T020 [P] Ensure fire-and-forget cost write in finalize handles Postgres unavailability gracefully: wrap `insert_cost_records()` call in try/except, log cost data as structured log on failure (provider, model, cost_usd for each entry) so costs are not silently lost. Verify this in src/retrieval_agent/graph/nodes/finalize.py.
- [x] T021 [P] Handle missing `user_id` in cost recording: in finalize, if `user_context.user_id` is empty/None, use `"anonymous"` as the user_id for cost_records (still record for observability). Verify in src/retrieval_agent/graph/nodes/finalize.py.
- [x] T022 [P] Add `total_cost_usd` field to `QueryMetadata` response model in src/retrieval_agent/api/models.py so REST `/api/internal/query` responses include per-request cost (the `ExecutionMeta` TypedDict field was already added in T003)
- [x] T023 Validate end-to-end using quickstart.md verification steps: send a multi-tool query, check cost_records in Postgres, verify Phoenix span attributes, call budget status endpoint, verify analytics extension
- [x] T024 Run `make lint` and fix any type errors or style issues introduced by cost tracking changes

---

## Dependencies & Execution Order

### Phase Dependencies

- **Setup (Phase 1)**: No dependencies — can start immediately. All tasks are [P].
- **Foundational (Phase 2)**: Depends on Phase 1 (T004 cost helper needed by insert function). BLOCKS all user stories.
- **US1 Cost Recording (Phase 3)**: Depends on Phase 1 (state field, cost helper) + Phase 2 (Postgres persistence). MVP milestone.
- **US2+US3 Budget API (Phase 4)**: Depends on Phase 1 (budget config) + Phase 2 (Postgres queries). Can start after Phase 2 even before US1 is done (budget endpoint works with seeded data).
- **Analytics Extension (Phase 5)**: Depends on Phase 2 only. Can run in parallel with Phase 3 or 4.
- **Polish (Phase 6)**: Depends on Phases 3-5 being substantially complete.

### User Story Dependencies

- **US1 (P1 — Cost Recording)**: Foundational data layer. No dependency on other stories. **MVP target.**
- **US2+US3 (P2 — Budget API + Config)**: Needs cost_records to exist in Postgres (Phase 2). Does NOT strictly depend on US1 being wired up — can develop and test with manually seeded records. Full integration requires US1.
- **US4 (P3 — Frontend Visibility)**: Out of scope for LRA backend. Frontend team consumes the `/api/glass-box/budget` endpoint delivered by US2.

### Within Phase 3 (US1)

```
T007 (gate) ──────┐
T008 (agent) ─────┤
T009 (direct_resp) ┼── all [P], independent ──→ T012 (tool_node) ──→ T013 (finalize)
T010 (judge) ─────┤
T011 (perplexity) ─┘
```

T007-T011 touch different files and can all run in parallel. T012 depends on T011 (processes Perplexity cost events). T013 depends on all prior US1 tasks (aggregates everything).

### Parallel Opportunities

```bash
# Phase 1 — all four tasks in parallel:
T001 (budgets.yaml) | T002 (config.py) | T003 (state.py) | T004 (cost_tracking.py)

# Phase 3 — five node instrumentations in parallel:
T007 (gate) | T008 (agent) | T009 (direct_response) | T010 (judge) | T011 (perplexity)

# Phase 4 — models + helper in parallel:
T014 (response models) | T015 (budget resolver)

# Phase 5 — can overlap with Phase 4:
T018 (analytics SQL) | T019 (analytics response)

# Phase 6 — edge case tasks in parallel:
T020 (graceful degradation) | T021 (anonymous user) | T022 (ExecutionMeta field)
```

---

## Implementation Strategy

### MVP First (User Story 1 Only)

1. Complete Phase 1: Setup (T001-T004, all parallel)
2. Complete Phase 2: Foundational (T005-T006, sequential)
3. Complete Phase 3: US1 Cost Recording (T007-T013)
4. **STOP and VALIDATE**: Send query, check Postgres for cost_records, verify Phoenix span attributes
5. Deploy — cost data is now flowing for all requests

### Incremental Delivery

1. Setup + Foundational → Infrastructure ready
2. Add US1 → Test independently → Deploy (MVP: cost data flowing)
3. Add US2+US3 → Test independently → Deploy (budget API + config live)
4. Add Analytics Extension → Test → Deploy (admin dashboards have cost data)
5. Polish → Edge cases, validation, lint

### Task Count Summary

| Phase | Tasks | Parallel Opportunities |
|---|---|---|
| Phase 1: Setup | 4 | All 4 parallel |
| Phase 2: Foundational | 2 | Sequential |
| Phase 3: US1 Cost Recording | 7 | 5 parallel + 2 sequential |
| Phase 4: US2+US3 Budget API | 4 | 2 parallel + 2 sequential |
| Phase 5: Analytics Extension | 2 | 2 parallel |
| Phase 6: Polish | 5 | 3 parallel + 2 sequential |
| **Total** | **24** | |

---

## Notes

- [P] tasks = different files, no dependencies
- [Story] label maps task to specific user story for traceability
- US4 (Frontend Budget Visibility) has no backend tasks — frontend team consumes the `/api/glass-box/budget` endpoint
- AKB cost capture is built into the data model (provider="akb") but records zero until AKB reports costs — no separate tasks needed
- Cost recording is fire-and-forget — never blocks the user request, logs on failure
- All Postgres DDL is idempotent (CREATE TABLE IF NOT EXISTS) — safe to run on every startup
