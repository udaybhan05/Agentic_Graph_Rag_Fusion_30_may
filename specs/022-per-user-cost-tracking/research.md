# Research: Per-User Cost Tracking

**Feature**: 022-per-user-cost-tracking  
**Date**: 2026-04-24

---

## 1. Cost Collection Mechanism (Graph-Wide)

**Decision**: Accumulate per-invocation cost entries in a new `_cost_entries` state field using an append-only reducer, then persist from `finalize`.

**Rationale**:
- Matches the existing `tool_output_metas` accumulation pattern (append-only list reducer across nodes).
- Each LLM entry point (gate, agent, direct_response, judge) appends its own `CostEntry` dict after the LLM call returns.
- Perplexity tool costs are appended inside the tool factory's `_invoke` wrapper (before `format_perplexity_output` discards the `usage` dict).
- `finalize` reads the accumulated list, sums totals, emits span attributes, and fires the async Postgres write.
- No contextvars needed — LangGraph state is the single source of truth.

**Alternatives considered**:
- **Contextvar-based accumulator**: Simpler but fragile under LangGraph's async task boundaries (judge runs in a separate `asyncio.create_task`). State reducer is safer.
- **LiteLLM callback handler**: LiteLLM supports `success_callback` hooks, but the project explicitly disables LiteLLM telemetry callbacks (`disable_litellm_telemetry_callbacks`). Adding a custom callback contradicts this design choice.
- **Post-hoc span scraping**: Read token counts from Phoenix spans after execution. Too late for real-time budget status; adds Phoenix dependency to the hot path.

---

## 2. LLM Cost Calculation

**Decision**: Use `litellm.completion_cost(completion_response=response)` with the raw LiteLLM response object.

**Rationale**:
- Already proven in `evaluation/model_comparison.py` (line 412).
- Accepts the full response object, which carries exact token counts and model identifier — no string approximation needed.
- LiteLLM maintains an up-to-date pricing database for all supported providers (Anthropic, Vertex AI, OpenAI).
- Synchronous function — wrap in `asyncio.to_thread()` if called from async context (matches existing pattern).
- Falls back gracefully: returns 0.0 / raises `NotFoundError` for unknown models — catch and log warning.

**Integration points**:
- `generation/llm.py` `LLMGenerator.generate()` (line 469): After `litellm.acompletion()`, compute cost from `response`.
- `graph/nodes/agent.py`: Agent node uses `ChatLiteLLM` via LangChain; `AIMessage.response_metadata` contains the raw LiteLLM response with `usage` and `model`. Use `litellm.completion_cost(model=response_metadata["model_name"], prompt_tokens=usage["input_tokens"], completion_tokens=usage["output_tokens"])`.
- `graph/nodes/conversational_gate.py`: Uses Instructor-wrapped LiteLLM. Token usage available via response metadata.
- `graph/nodes/judge.py`: Returns `judge_usage` dict with `input_tokens`, `output_tokens`, `model_used`. Compute cost from these.

**Alternatives considered**:
- `litellm.completion_cost(model=..., prompt=..., completion=...)` with text strings: Less accurate (re-tokenizes), slower. Only useful when the response object is unavailable.

---

## 3. Perplexity Cost Capture

**Decision**: Extract token counts from Perplexity's `usage` dict and compute cost via `litellm.completion_cost()`. Also attempt `usage.cost.total_cost` if present (future-proofing).

**Rationale**:
- The current `PerplexityClient.complete_stream()` already captures `usage` from the API response (line 264-265 in `_perplexity_client.py`), but `format_perplexity_output()` discards it.
- Perplexity API returns `usage: {prompt_tokens, completion_tokens}` for all models. A `cost` sub-object may appear in future API versions — the spec assumes `usage.cost.total_cost`; we try it first, fall back to token-based calculation.
- LiteLLM's pricing database includes Perplexity models (e.g., `perplexity/sonar`, `perplexity/sonar-pro`). Token-based cost calculation works today.

**Implementation**:
- Modify `_perplexity_factory._invoke()` to capture the raw `result` dict (including `usage`) before formatting.
- Append a `CostEntry` to state (via return value or custom event) with: model, provider="perplexity", input_tokens, output_tokens, cost_usd, tool_name.
- Challenge: Perplexity tools are `StructuredTool` instances — they return a string, not structured data. State updates happen via the `tool_node`, not the tool itself.
- Solution: Emit a LangChain `adispatch_custom_event("cost_entry", {...})` from within `_invoke`. The `tool_node` already processes custom events for AG-UI; add a listener for `cost_entry` events that appends to a local list, then merges into state.

**Alternatives considered**:
- **Return usage in tool output string**: Fragile, requires parsing. Breaks tool output contract.
- **Module-level accumulator**: Thread-unsafe under concurrent tool execution.

---

## 4. Judge Cost Capture

**Decision**: The judge task returns its `judge_usage` dict (already contains `input_tokens`, `output_tokens`, `model_used`). `finalize` computes cost from this dict after `asyncio.wait_for()` reconciliation and appends a final `CostEntry` before persisting.

**Rationale**:
- The judge runs as `asyncio.create_task()` inside `finalize` (line 583-596). The reconciliation block (lines 761-804) already extracts `judge_usage`. Adding cost calculation there is natural.
- Judge cost entries are appended to the cost list after reconciliation, before the Postgres write fires.
- If the judge times out or errors, no judge cost entry is created (judge didn't complete, so cost may not have been incurred — or was incurred but is unmeasurable). Log a warning.

**Alternatives considered**:
- Accumulate judge cost in state via reducer: Not possible — the judge writes its verdict back via task result, not state update.

---

## 5. AKB Tool Cost Capture

**Decision**: Reserve `provider="akb"` in the data model. Record zero cost until AKB exposes cost data in API responses. Check for a `cost` or `usage` field in AKB HTTP responses.

**Rationale**:
- AKB is a separate service (Layer III) that makes internal LLM calls. LRA cannot compute AKB's costs — only AKB can.
- The `http_client.py` already parses AKB JSON responses. When AKB adds a cost field, LRA extracts it.
- Zero-cost entries still provide tool invocation counts for budget dashboards.

---

## 6. Postgres Table Schema & Write Pattern

**Decision**: New `cost_records` table in `metadata_pool`, created via idempotent DDL on startup (matching `conversation_metadata` pattern). Writes are fire-and-forget `asyncio.create_task()`.

**Rationale**:
- No Alembic in this project — all schemas bootstrap idempotently via `CREATE TABLE IF NOT EXISTS`.
- The `metadata_pool.py` `_ensure_metadata_table()` pattern is proven and gracefully handles failures.
- Add a `_COST_RECORDS_DDL` constant and a `_ensure_cost_records_table()` function, called from `open_metadata_pool()` alongside the existing table creation.
- Fire-and-forget write via new `insert_cost_records(entries: list[CostEntry])` function using `execute_metadata()`.
- Batch INSERT for all entries in a single request (typically 2-6 rows per request).

**Table DDL**:
```sql
CREATE TABLE IF NOT EXISTS cost_records (
    id BIGSERIAL PRIMARY KEY,
    span_id VARCHAR(32) NOT NULL,          -- Phoenix span_id, per-request grouping
    user_id VARCHAR(255) NOT NULL DEFAULT 'anonymous',
    thread_id VARCHAR(255),                -- conversation thread
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    provider VARCHAR(64) NOT NULL,         -- anthropic, vertex_ai, openai, perplexity, google, akb-inference
    model VARCHAR(128) NOT NULL,           -- e.g., claude-haiku-4-5, gemini-2.5-flash, BAAI/bge-reranker-base
    node_name VARCHAR(64),                 -- gate, agent, direct_response, judge, tool
    tool_name VARCHAR(128),                -- e.g., perplexity_search (null for LLM nodes)
    operation VARCHAR(64),                 -- AKB sub-operation: reranking, sql_generation, sql_template_matching
    origin VARCHAR(16) NOT NULL DEFAULT 'lra', -- lra = LRA's own costs, akb = AKB-reported
    input_tokens INTEGER,                  -- NULL = unknown (AKB reranker), 0 = no tokens
    output_tokens INTEGER,                 -- NULL = unknown
    cost_usd NUMERIC(12,6) NOT NULL DEFAULT 0,
    cost_source VARCHAR(32) DEFAULT 'computed' -- computed, api_response, api_response_partial, zero_fallback
);

CREATE INDEX IF NOT EXISTS idx_cost_records_user_month
    ON cost_records(user_id, date_trunc('month', created_at));

CREATE INDEX IF NOT EXISTS idx_cost_records_span
    ON cost_records(span_id);

CREATE INDEX IF NOT EXISTS idx_cost_records_created
    ON cost_records(created_at DESC);
```

**Alternatives considered**:
- **JSONB column in `conversation_metadata`**: Would make per-model aggregation require JSON path queries — much slower for budget status.
- **Separate database**: Overhead of a second connection pool. The metadata_pool Postgres is appropriate.
- **Alembic migrations**: Would require adding a dependency and migration infrastructure that doesn't exist in this project.

---

## 7. Budget Configuration

**Decision**: New `configs/budgets.yaml` file with a `BudgetsConfig` Pydantic model added to `Settings`. Role-to-limit mapping with a default tier.

**Rationale**:
- Follows the project's one-concern-per-file YAML pattern (`settings.yaml`, `tools.yaml`, `generation.yaml`, `infra.yaml`, `evaluation.yaml`).
- A dedicated file keeps budget config discoverable and editable without touching unrelated settings.
- `BudgetsConfig` fields: `enabled: bool`, `default_monthly_limit_usd: float`, `roles: dict[str, RoleBudgetConfig]`.
- `RoleBudgetConfig` fields: `monthly_limit_usd: float | None` (None = unlimited).
- Env var overrides work automatically: `BUDGETS__ROLES__ANALYST__MONTHLY_LIMIT_USD=50`.
- No hot reload — requires restart. Consistent with all other config in this project. The spec says "without redeployment" which means a config change + container restart (no code change needed).

**Example YAML**:
```yaml
budgets:
  enabled: true
  default_monthly_limit_usd: 25.00
  roles:
    analyst: { monthly_limit_usd: 50.00 }
    manager: { monthly_limit_usd: 200.00 }
    admin: { monthly_limit_usd: null }    # unlimited
```

**Alternatives considered**:
- **Section in `infra.yaml`**: Would work but mixes operational infra with business policy. Separate file is cleaner.
- **Database-backed config**: Overkill for ~5-10 role tiers. YAML is sufficient for the informational-only phase.

---

## 8. Analytics Extension (Platform-Wide Cost Aggregates)

**Decision**: Extend the existing `GET /api/internal/analytics` endpoint with cost-related fields in the response. Add a new CTE to the analytics SQL that aggregates from `cost_records`.

**Rationale**:
- The analytics endpoint already runs complex SQL CTEs against `conversation_metadata`. Adding a cost CTE that joins/unions `cost_records` data is natural.
- New response fields: `total_cost_usd`, `cost_by_provider` (dict), `cost_by_model` (top 10 by spend), `cost_trend` (per time bucket).
- Reuses the existing `hours` and `bucket_minutes` query parameters for time windowing.
- No new endpoint needed — admin dashboards already consume `/api/internal/analytics`.

**Alternatives considered**:
- **Separate `/api/internal/cost-analytics` endpoint**: More REST-pure but fragments the admin dashboard experience. Single endpoint is simpler.

---

## 9. State Field Design

**Decision**: Add `_cost_entries: Annotated[list[dict], accumulate_cost_entries]` to `RetrievalState` (prefixed with `_` to exclude from `PublicState`).

**Rationale**:
- `_` prefix convention already used for internal fields (`_tool_latency_ms`, `_graph_start_time`, `_model_fallback_reason`).
- Reducer appends new entries (same pattern as `accumulate_tool_output_meta`).
- Each entry is a dict: `{provider, model, node_name, tool_name, input_tokens, output_tokens, cost_usd, cost_source}`.
- `finalize` reads the list, computes totals, emits span attributes, fires Postgres write.

---

## 10. Span Attributes

**Decision**: Emit `execution.total_cost_usd` (float) and `execution.cost_breakdown` (JSON string) as span attributes in `finalize`.

**Rationale**:
- Follows existing pattern: `add_node_attributes("finalize", span=node_span, **{"execution.total_cost_usd": total, "execution.cost_breakdown": json.dumps(breakdown)})`.
- `cost_breakdown` is a JSON-serialized list of `{provider, model, cost_usd}` dicts — Phoenix stores it as a string attribute, queryable via JSON path in the UI.
- Enables cost filtering/sorting in Phoenix without Postgres joins — operators can find expensive requests directly.

---

## Summary of Technology Choices

| Decision Area | Choice | Key Reason |
|---|---|---|
| Cost accumulation | State field with append reducer | Matches existing `tool_output_metas` pattern |
| LLM cost calculation | `litellm.completion_cost(completion_response=...)` | Proven in codebase, uses exact token counts |
| Perplexity cost | `adispatch_custom_event("cost_entry")` from tool | Only way to propagate structured data from StructuredTool |
| Judge cost | Computed in finalize after reconciliation | Natural extension of existing judge flow |
| Storage | `cost_records` table in metadata_pool Postgres | Relational for aggregation, idempotent DDL |
| Budget config | New `configs/budgets.yaml` | One-concern-per-file pattern |
| Analytics | Extend existing `/api/internal/analytics` | Reuses admin dashboard surface |
| Span attributes | `execution.total_cost_usd` + `execution.cost_breakdown` | Phoenix queryability |
