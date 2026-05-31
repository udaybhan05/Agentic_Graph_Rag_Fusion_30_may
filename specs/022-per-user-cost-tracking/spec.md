# Feature Specification: Per-User Cost Tracking & Role-Based Budgets

**Feature Branch**: `022-per-user-cost-tracking`  
**Created**: 2026-04-24  
**Status**: Draft  
**Input**: User description: "Track actual costs per user per request — every agent execution should record how much it cost in USD, broken down by LLM provider/model and Perplexity model. Perplexity costs from API response. LLM costs calculated per model via token counts. Budget status API. Frontend visibility. Role-based budget configuration."

## Clarifications

### Session 2026-04-24

- Q: What happens when a user exceeds their monthly budget — soft limit, hard block, or notification? → A: Budget is informational only in this phase. Enforcement (blocking requests) is explicitly out of scope — the correct service boundary for enforcement across Glass Box repos has not been decided yet.
- Q: Who can access the budget status endpoint — any caller, self-only, or self + admin? → A: Self-only. The endpoint returns budget data scoped to the calling user's `user_id`. No cross-user queries from this service.
- Q: How long are granular cost records retained? → A: Indefinitely. All granular cost records are kept forever — no purge or aggregation lifecycle.
- Q: Should the budget status endpoint support querying previous months? → A: Yes. Optional month parameter, defaults to current month, accepts any past month.
- Q: Should AKB tool execution costs (domain_search, graph_search, sql_search) be tracked? → A: Yes, in scope with dependency. LRA captures AKB-reported costs when AKB exposes them in API responses (e.g., via LiteLLM integration on the AKB side). Records zero until AKB is updated. The data model must support AKB as a cost source from day one.
- Q: How does the budget status endpoint resolve the caller's role? → A: Caller passes `role` as a query parameter. GBBE (the NestJS gateway) extracts role from JWT claims and forwards it — consistent with the existing proxy-trust model used by all LRA endpoints for `user_context`.
- Q: How should cost line items be grouped per request? → A: Reuse existing Phoenix `span_id` (already captured per request before `graph.ainvoke()`). This serves as the unique per-request grouping key and enables direct cost-to-trace correlation in Phoenix.
- Q: Should the budget status for past months use the current config or a historical snapshot? → A: Always use current budget config. No monthly snapshots — past months show today's limits. Historical budget versioning is deferred; simplicity is appropriate for the informational-only phase.
- Q: Should per-request cost totals be emitted as Phoenix span attributes? → A: Yes. Emit `execution.total_cost_usd` and `execution.cost_breakdown` as span attributes on the root span in `finalize`. Enables cost filtering/sorting in Phoenix UI without joining Postgres.
- Q: Where should the budget status endpoint be mounted? → A: Both surfaces. `/api/glass-box/budget` for user self-service (my spend, my budget). Existing `/api/internal/analytics` extended with platform-wide cost aggregates for admin dashboards.
- Q: Where should cost records live in the database? → A: New `cost_records` table in the existing `metadata_pool` Postgres, with indexed columns for user_id, timestamp, model, provider. Not embedded in JSONB — relational table enables efficient per-user, per-model, per-month aggregation.
- Q: How should cost records be written to Postgres? → A: Fire-and-forget `asyncio.create_task()` after the response is built. Logs on failure, never blocks the user request. No batching or queuing infrastructure needed.
- Q: What decimal precision for USD cost values? → A: 6 decimal places — `NUMERIC(12,6)` in Postgres. Covers sub-cent LLM costs (e.g., $0.000312 for a Haiku gate call). Same precision in API responses.

## User Scenarios & Testing *(mandatory)*

### User Story 1 — Cost Recording per Request (Priority: P1)

Every time a user sends a query, the system records the total USD cost of that request, broken down by each LLM model invoked (e.g., Haiku for gate, Sonnet for agent, Gemini for judge) and each Perplexity model used (e.g., sonar for search, sonar-pro for research). The cost is associated with the user's `user_id`.

- **LLM costs** are computed from token counts (input + output) per model using LiteLLM's built-in pricing database (`litellm.completion_cost()`), which already maintains up-to-date rates for all supported providers. No hardcoded pricing needed.
- **Perplexity costs** are captured directly from the Perplexity API response (`usage.cost.total_cost`), not estimated — there is no need to hardcode Perplexity pricing.
- **AKB tool costs** (domain_search, graph_search, sql_search) are captured from AKB API responses when available. AKB is a separate service (Layer III) that internally makes LLM calls for embeddings, reranking, text-to-SQL, and Cypher generation. Once AKB is updated to report costs (e.g., via its own LiteLLM integration), LRA captures and records them. Until then, AKB tool cost is recorded as zero.
- A single user request may invoke multiple models across multiple graph nodes (gate, agent, direct_response, judge), multiple Perplexity tool calls, and multiple AKB tool calls. All must be captured and attributed.

**Why this priority**: Without cost recording, none of the other stories (budgets, visibility) are possible. This is the foundational data layer.

**Independent Test**: Send a multi-tool query as a known user. Verify that the persisted cost record contains per-model LLM cost breakdowns and per-call Perplexity costs, and that they sum to a non-zero total.

**Acceptance Scenarios**:

1. **Given** a user sends a substantive query that triggers the gate (Haiku), agent (Sonnet), one Perplexity search, and the judge (Gemini), **When** the request completes, **Then** the system persists a cost record with four line items (one per model/call), each showing model name, token counts, and USD cost; the Perplexity line item's cost matches the value from the API response.
2. **Given** a user sends a conversational greeting (routed to direct_response, no tools), **When** the request completes, **Then** the cost record contains only the gate + direct_response model costs; Perplexity cost is zero.
3. **Given** a request invokes Perplexity multiple times in one turn (e.g., `perplexity_search` + `perplexity_reason`), **When** the request completes, **Then** each Perplexity call appears as a separate line item with its own cost from the API response.
4. **Given** the Perplexity API response does not include cost data (e.g., field missing or null), **When** the request completes, **Then** the Perplexity line item records zero cost and the system logs a warning — it does not fail the request.

---

### User Story 2 — Budget Status API (Priority: P2)

The frontend can query an endpoint to retrieve the calling user's current monthly spend versus their role's monthly budget. The endpoint is scoped to the caller's own `user_id` — no cross-user queries are supported. The response includes a per-model breakdown of both LLM and Perplexity costs, the total spend, the budget limit, and the remaining balance.

**Why this priority**: Once costs are recorded (P1), the budget status API enables both frontend visibility (P3) and future enforcement. It is the single source of truth for "how much has this user spent."

**Independent Test**: Seed a few cost records for a test user. Call the budget status endpoint. Verify the response contains correct monthly totals, per-model breakdowns, and the correct budget limit for the user's role.

**Acceptance Scenarios**:

1. **Given** a user with role "analyst" has made 10 requests this month costing $0.47 total, and the "analyst" budget is $50/month, **When** the budget status endpoint is called for that user, **Then** the response shows `spent: 0.47`, `budget: 50.00`, `remaining: 49.53`, plus per-model breakdowns.
2. **Given** a user has made zero requests this month, **When** the budget status endpoint is called, **Then** the response shows `spent: 0.00` with the correct budget for their role.
3. **Given** a user's role is not found in the budget configuration, **When** the budget status endpoint is called, **Then** the response returns the default budget tier (or indicates no budget is configured) rather than failing.
4. **Given** it is the first day of a new month, **When** the budget status endpoint is called, **Then** the monthly spend resets to zero (prior month's data remains queryable but does not count toward the current budget).
5. **Given** a user spent $23.10 in March 2026, **When** the budget status endpoint is called with `month=2026-03`, **Then** the response shows the March spend breakdown and the current budget limit for that role (no historical budget snapshots — always uses current config).

---

### User Story 3 — Role-Based Budget Configuration (Priority: P2)

Budget limits are configured per role (e.g., "analyst": $50/month, "manager": $200/month, "admin": unlimited), not per individual user. Configuration lives in a YAML config file consistent with the project's existing configuration pattern. Changes to budget configuration take effect without code redeployment (YAML edit + container restart — consistent with all other config in this project; no hot reload).

**Why this priority**: Same priority as the API — the API needs budget data to return meaningful results. Decoupled from per-user configuration to keep management simple as the user base grows.

**Independent Test**: Set a role budget to $10 in config. Verify the budget status API returns $10 for users with that role.

**Acceptance Scenarios**:

1. **Given** the budget config defines `analyst: 50.00`, **When** a user with role "analyst" queries their budget status, **Then** the budget limit shown is $50.00.
2. **Given** a role is not listed in the budget config, **When** a user with that role queries their budget, **Then** the system applies a configurable default budget.
3. **Given** the budget config defines `admin: null` (unlimited), **When** an admin queries their budget, **Then** the response indicates unlimited budget with no remaining-balance calculation.

---

### User Story 4 — Frontend Budget Visibility (Priority: P3)

Users can see their current monthly usage and remaining budget in the frontend. The frontend calls the budget status API and displays: total spend this month, budget limit, remaining balance, and a per-model cost breakdown.

**Why this priority**: This is the presentation layer — valuable but fully dependent on P1 and P2 being complete.

**Independent Test**: With a user who has recorded costs, load the frontend budget view. Verify it displays the correct spend, budget, and breakdown matching the API response.

**Acceptance Scenarios**:

1. **Given** a user has spent $12.30 of a $50 budget, **When** they view their usage dashboard, **Then** they see their total spend, remaining budget, and a breakdown by model.
2. **Given** a user has exceeded 80% of their monthly budget, **When** they view their usage, **Then** a visual warning indicates they are approaching their limit.
3. **Given** a user has an unlimited budget (admin role), **When** they view their usage, **Then** spend is shown but no limit or remaining balance is displayed.

---

### Edge Cases

- What happens when the Postgres analytics database is unavailable? Cost recording must degrade gracefully — log the cost data and do not fail the user request.
- What happens when `user_id` is missing from the request? Cost is still recorded for observability (attributed to "anonymous") but does not count toward any budget.
- What happens when LiteLLM's pricing database does not have rates for a model? Log a warning, record zero cost for that model's line item, and continue.
- What happens when a request is aborted mid-execution (e.g., client disconnect)? Any costs already incurred up to that point should still be recorded. **Accepted risk**: if the graph aborts before `finalize` executes, cost entries accumulated in state are lost — they are only persisted to Postgres from `finalize`. This is acceptable because: (a) aborted requests are rare, (b) Phoenix span attributes for individual LLM calls still capture token counts independently, and (c) adding a graph-level error handler for partial cost persistence would add significant complexity for marginal value.
- How are costs handled for the judge node, which runs in parallel with finalize? The judge's cost must be captured and included in the total even though it completes asynchronously.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: System MUST record the USD cost of every agent execution, broken down by each LLM model invocation, each Perplexity API call, and each AKB tool call (when AKB reports cost data).
- **FR-002**: LLM costs MUST be computed from actual token counts (input + output) per model, using LiteLLM's pricing database — not hardcoded rates.
- **FR-003**: Perplexity costs MUST be captured from the Perplexity API response field (`usage.cost.total_cost`) when available; when absent, costs MUST be computed from the response's token counts (`usage.prompt_tokens`, `usage.completion_tokens`) via LiteLLM's pricing database. Costs MUST NOT be hardcoded.
- **FR-004**: Each cost record MUST be associated with the requesting user's `user_id`.
- **FR-005**: Cost records MUST be persisted to a dedicated `cost_records` table in the existing `metadata_pool` Postgres, with indexed columns for `user_id`, `timestamp`, `model`, and `provider`, supporting efficient per-user, per-model, per-month aggregation. Records are retained indefinitely.
- **FR-006**: System MUST expose a budget status endpoint returning: current monthly spend, budget limit, remaining balance, and per-model cost breakdown, scoped to the calling user's own `user_id`. The caller provides `user_id` and `role` as query parameters (GBBE extracts these from JWT claims before proxying). The endpoint MUST accept an optional `month` parameter (defaults to current month) to query any historical month.
- **FR-007**: Budget limits MUST be configurable per role (not per individual user) via YAML configuration.
- **FR-008**: System MUST provide a default budget for roles not explicitly configured.
- **FR-009**: Monthly spend MUST reset on calendar month boundaries (UTC).
- **FR-010**: Cost recording failure MUST NOT cause the user's request to fail. Cost persistence is fire-and-forget (`asyncio.create_task()`), non-blocking, with structured logging on failure.
- **FR-011**: System MUST capture costs from all LLM entry points: gate model, agent model, direct_response model, and judge model (including fallback model).
- **FR-012**: When a single request triggers multiple Perplexity tool calls, each call's cost MUST be recorded as a separate line item.
- **FR-013**: The user-facing budget status endpoint MUST be mounted at `/api/glass-box/budget`, accessible to the frontend for rendering user-facing usage dashboards.
- **FR-014**: The existing `/api/internal/analytics` endpoint MUST be extended with platform-wide cost aggregates (total cost, cost per model distribution, cost trends) for admin dashboards.
- **FR-015**: The `finalize` node MUST emit `execution.total_cost_usd` and `execution.cost_breakdown` as Phoenix span attributes on the root span, enabling cost filtering and sorting in the Phoenix UI without requiring Postgres joins.

### Key Entities

- **CostRecord**: Represents the cost of a single LLM invocation, Perplexity call, or AKB tool call within a request. Stored in a dedicated `cost_records` table. Attributes: user ID, conversation/thread ID, Phoenix `span_id` (per-request grouping key — enables cost-to-trace correlation), request timestamp, model identifier, provider (e.g., "anthropic", "vertex_ai", "perplexity", "akb"), token counts (input, output — where available), cost in USD as `NUMERIC(12,6)`, source of cost data (API response vs. computed), tool name (for tool-sourced costs).
- **MonthlySpend**: An aggregated view of a user's total spend in a given calendar month, with per-model subtotals. Derived from CostRecord data.
- **BudgetConfig**: Role-to-budget mapping. Attributes: role name, monthly limit in USD (null = unlimited), default budget for unmapped roles.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: 100% of agent executions produce a cost record with per-model breakdowns within 5 seconds of request completion.
- **SC-002**: Perplexity cost values in cost records match the values returned by the Perplexity API response with zero deviation (exact passthrough, no estimation).
- **SC-003**: Budget status queries return results within 500ms for any user with up to 10,000 requests in the current month.
- **SC-004**: Cost recording adds less than 50ms of latency to the end-to-end request path (non-blocking persistence).
- **SC-005**: Users can view their monthly spend and remaining budget in the frontend within one release cycle of the backend being deployed.
- **SC-006**: Zero user-facing request failures caused by cost tracking infrastructure issues (graceful degradation verified under Postgres outage conditions).

## Out of Scope

- **Budget enforcement** (blocking or throttling requests when budget is exceeded). The correct service boundary for enforcement across Glass Box repos is undecided. This spec delivers cost recording and informational budget status only.
- **Frontend UI implementation** — the exact design is owned by the frontend team; this spec provides the API contract.

## Assumptions

- The Perplexity API reliably returns `usage.cost.total_cost` in its response for all endpoint types (search, ask, reason, research). If this field is absent for some endpoints, the system records zero and logs a warning.
- LiteLLM's pricing database covers all models currently in use (Anthropic Haiku/Sonnet, Google Gemini, OpenAI). For any model not in LiteLLM's database, cost is recorded as zero with a warning.
- The existing Postgres analytics infrastructure (`metadata_pool`) is the appropriate persistence target. A new `cost_records` table is created in this database — no new database instance is needed.
- `user_context.role` as sent by the frontend/client maps directly to budget configuration role names. No role hierarchy or inheritance is assumed.
- Monthly budget periods use UTC calendar months (1st 00:00:00 UTC to last day 23:59:59 UTC).
- The frontend integration (P3) will consume a REST API endpoint — the exact UI design is out of scope for this spec and will be determined by the frontend team.
- AKB does not currently report cost data in its API responses. The CostRecord data model supports AKB as a provider from day one; actual cost capture begins when AKB exposes cost fields. Until then, AKB tool costs are recorded as zero.
