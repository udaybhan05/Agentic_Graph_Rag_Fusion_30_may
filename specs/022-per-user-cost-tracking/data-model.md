# Data Model: Per-User Cost Tracking

**Feature**: 022-per-user-cost-tracking  
**Date**: 2026-04-24

---

## Entities

### CostEntry (In-Memory, Graph State)

Transient dict accumulated in `RetrievalState._cost_entries` during graph execution. Each LLM invocation, Perplexity call, or AKB tool call produces one entry.

| Field | Type | Description |
|---|---|---|
| `provider` | `str` | LLM provider identifier: `"anthropic"`, `"vertex_ai"`, `"openai"`, `"perplexity"`, `"google"`, `"akb-inference"` |
| `model` | `str` | Model identifier as used by LiteLLM (e.g., `"claude-haiku-4-5"`, `"vertex_ai/gemini-2.5-flash"`) or AKB-reported (e.g., `"BAAI/bge-reranker-base"`) |
| `node_name` | `str` | Graph node that triggered the invocation: `"gate"`, `"agent"`, `"direct_response"`, `"judge"`, `"tool"` |
| `tool_name` | `str \| None` | Tool name for tool-sourced costs (e.g., `"perplexity_search"`, `"domain_search"`). `None` for LLM nodes. |
| `operation` | `str \| None` | Sub-operation within a tool, populated from AKB `usage.entries` (e.g., `"reranking"`, `"sql_generation"`, `"sql_template_matching"`). `None` for LRA LLM nodes and Perplexity tools. |
| `origin` | `str` | Where the cost was incurred: `"lra"` for LRA's own LLM calls, `"akb"` for costs reported by AKB. Distinguishes LRA Gemini calls from AKB Gemini calls when both use the same provider. |
| `input_tokens` | `int \| None` | Input/prompt token count. `None` means "unknown" (AKB reranker case); `0` means "no tokens used". |
| `output_tokens` | `int \| None` | Output/completion token count. Same `None` semantics as `input_tokens`. |
| `cost_usd` | `float` | Computed USD cost (6 decimal precision in Postgres) |
| `cost_source` | `str` | How cost was determined: `"computed"` (LiteLLM pricing), `"api_response"` (Perplexity/AKB), `"api_response_partial"` (AKB `is_complete: false`), `"zero_fallback"` (unknown model/error) |

**Reducer**: `accumulate_cost_entries` — appends new entries to existing list (same pattern as `accumulate_tool_output_meta`).

**Lifecycle**: Created per-invocation in graph nodes. Accumulated across all nodes in a single request. Read by `finalize` for persistence and span attributes. Discarded after request (not in `PublicState`).

---

### CostRecord (Postgres, Persistent)

One row per LLM/tool invocation, persisted in `cost_records` table in the `metadata_pool` Postgres database.

| Column | Postgres Type | Constraints | Description |
|---|---|---|---|
| `id` | `BIGSERIAL` | `PRIMARY KEY` | Auto-increment surrogate key |
| `span_id` | `VARCHAR(32)` | `NOT NULL`, indexed | Phoenix span ID — per-request grouping key for cost-to-trace correlation |
| `user_id` | `VARCHAR(255)` | `NOT NULL DEFAULT 'anonymous'`, indexed (composite) | Requesting user's ID from `user_context` |
| `thread_id` | `VARCHAR(255)` | nullable | Conversation thread ID for thread-level cost aggregation |
| `created_at` | `TIMESTAMP WITH TIME ZONE` | `DEFAULT CURRENT_TIMESTAMP`, indexed | Request timestamp |
| `provider` | `VARCHAR(64)` | `NOT NULL` | LLM provider — AKB entries use AKB's own provider values (e.g., `"google"`, `"akb-inference"`) |
| `model` | `VARCHAR(128)` | `NOT NULL` | Model identifier |
| `node_name` | `VARCHAR(64)` | nullable | Graph node name |
| `tool_name` | `VARCHAR(128)` | nullable | Tool name (for tool-sourced costs) |
| `operation` | `VARCHAR(64)` | nullable | Sub-operation within a tool (AKB: `"reranking"`, `"sql_generation"`, etc.) |
| `origin` | `VARCHAR(16)` | `NOT NULL DEFAULT 'lra'` | `"lra"` = LRA's own costs, `"akb"` = AKB-reported costs |
| `input_tokens` | `INTEGER` | nullable | Input token count. `NULL` = unknown (AKB reranker). |
| `output_tokens` | `INTEGER` | nullable | Output token count. `NULL` = unknown. |
| `cost_usd` | `NUMERIC(12,6)` | `NOT NULL DEFAULT 0` | USD cost (6 decimal places) |
| `cost_source` | `VARCHAR(32)` | `DEFAULT 'computed'` | Cost derivation method |

**Indexes**:
- `idx_cost_records_user_month` on `(user_id, date_trunc('month', created_at))` — budget status queries
- `idx_cost_records_span` on `(span_id)` — per-request cost lookup
- `idx_cost_records_created` on `(created_at DESC)` — time-range analytics

**Retention**: Indefinite. No purge or aggregation lifecycle.

**Write pattern**: Batch `INSERT` via fire-and-forget `asyncio.create_task()` from `finalize`. Non-blocking. Logs on failure, never fails the user request.

---

### BudgetConfig (YAML, In-Memory)

Loaded from `configs/budgets.yaml` via Pydantic settings. Cached in memory via `@lru_cache`.

```python
class RoleBudgetConfig(BaseModel):
    monthly_limit_usd: float | None = None  # None = unlimited

class BudgetsConfig(BaseModel):
    enabled: bool = True
    default_monthly_limit_usd: float = 25.00
    roles: dict[str, RoleBudgetConfig] = Field(default_factory=dict)
```

| Field | Type | Default | Description |
|---|---|---|---|
| `enabled` | `bool` | `True` | Feature flag for cost tracking |
| `default_monthly_limit_usd` | `float` | `25.00` | Budget applied when role not in `roles` map |
| `roles` | `dict[str, RoleBudgetConfig]` | `{}` | Role name → budget config mapping |

**`RoleBudgetConfig`**:
| Field | Type | Default | Description |
|---|---|---|---|
| `monthly_limit_usd` | `float \| None` | `None` | Monthly USD limit. `None` = unlimited. |

**Env var overrides**: `BUDGETS__DEFAULT_MONTHLY_LIMIT_USD=50`, `BUDGETS__ROLES__ANALYST__MONTHLY_LIMIT_USD=100`

---

### MonthlySpend (Derived, Query-Time)

Not a stored entity — computed by aggregating `cost_records` at query time.

```sql
SELECT
    user_id,
    date_trunc('month', created_at) AS month,
    SUM(cost_usd) AS total_spent,
    provider,
    model,
    SUM(cost_usd) AS model_cost,
    SUM(input_tokens) AS model_input_tokens,
    SUM(output_tokens) AS model_output_tokens,
    COUNT(*) AS invocation_count
FROM cost_records
WHERE user_id = $1
  AND created_at >= date_trunc('month', $2::timestamptz)
  AND created_at < date_trunc('month', $2::timestamptz) + interval '1 month'
GROUP BY user_id, date_trunc('month', created_at), provider, model
ORDER BY model_cost DESC;
```

**Response shape** (API):

```python
class ModelCostBreakdown(BaseModel):
    provider: str
    model: str
    cost_usd: float
    input_tokens: int
    output_tokens: int
    invocation_count: int

class BudgetStatusResponse(BaseModel):
    user_id: str
    role: str
    month: str                        # "2026-04" ISO format
    spent_usd: float                  # total spend this month
    budget_usd: float | None          # None = unlimited
    remaining_usd: float | None       # None = unlimited
    breakdown: list[ModelCostBreakdown]
    budget_utilization_pct: float | None  # spent/budget * 100, None if unlimited
```

---

## Relationships

```
BudgetConfig (YAML)
    └── defines budget for → Role
                                └── user_context.role maps to

CostRecord (Postgres)
    ├── belongs to → User (via user_id)
    ├── belongs to → Thread (via thread_id)
    ├── correlated with → Phoenix Trace (via span_id)
    └── aggregates into → MonthlySpend (via query)

CostEntry (State)
    └── persisted as → CostRecord (via finalize → insert_cost_records)
```

---

## State Transitions

`CostEntry` lifecycle within a single request:

```
[Node executes LLM call]
    → CostEntry dict created with provider, model, tokens, cost
    → Appended to state._cost_entries via reducer

[finalize node]
    → Reads all _cost_entries
    → Appends judge cost entry (after reconciliation)
    → Computes total_cost_usd
    → Emits span attributes (execution.total_cost_usd, execution.cost_breakdown)
    → Fires asyncio.create_task(insert_cost_records(...))
    → Request completes (Postgres write in background)
```

No state machine — cost entries are append-only and immutable once created.
