# Quickstart: Per-User Cost Tracking

**Feature**: 022-per-user-cost-tracking

---

## Prerequisites

- Postgres running for `metadata_pool` (e.g., `docker compose up postgres -d`)
- `CHECKPOINTER__BACKEND=postgres` and `CHECKPOINTER__POSTGRES_URL` set
- Agent running locally (`make agent-real`)

## Verify Cost Recording

1. **Send a request with tools** (triggers gate + agent + tools + judge):

```bash
make query
# or directly:
curl -X POST http://localhost:8000/api/internal/query \
  -H "Content-Type: application/json" \
  -d '{
    "query": "What are the latest company policies?",
    "user_context": {"user_id": "test-user-1", "role": "analyst"},
    "tools": [{"name": "legal", "description": "Legal KB", "parameters": {"type": "object", "properties": {}}}]
  }'
```

2. **Check cost records in Postgres**:

```bash
docker exec -it <postgres-container> psql -U retrieval -d conversations \
  -c "SELECT span_id, provider, model, node_name, input_tokens, output_tokens, cost_usd, cost_source FROM cost_records ORDER BY created_at DESC LIMIT 10;"
```

3. **Verify span attributes in Phoenix** (http://localhost:6006):
   - Find the trace for your request
   - Check for `execution.total_cost_usd` and `execution.cost_breakdown` attributes

## Verify Budget Status API

```bash
# Current month
curl "http://localhost:8000/api/glass-box/budget?user_id=test-user-1&role=analyst"

# Specific past month
curl "http://localhost:8000/api/glass-box/budget?user_id=test-user-1&role=analyst&month=2026-03"
```

Expected response:
```json
{
  "user_id": "test-user-1",
  "role": "analyst",
  "month": "2026-04",
  "spent_usd": 0.004521,
  "budget_usd": 50.0,
  "remaining_usd": 49.995479,
  "budget_utilization_pct": 0.01,
  "breakdown": [
    {"provider": "vertex_ai", "model": "gemini-2.5-flash", "cost_usd": 0.003210, ...},
    {"provider": "anthropic", "model": "claude-haiku-4-5", "cost_usd": 0.000312, ...}
  ]
}
```

## Verify Analytics Extension

```bash
curl "http://localhost:8000/api/internal/analytics?hours=24" \
  -H "X-Proxy-Secret: <your-secret>"
```

Check for new fields in response: `summary.total_cost_usd`, `cost_by_provider`, `cost_by_model`, `timeline[].cost_usd`.

## Configure Budgets

Edit `configs/budgets.yaml`:

```yaml
budgets:
  enabled: true
  default_monthly_limit_usd: 25.00
  roles:
    analyst: { monthly_limit_usd: 50.00 }
    manager: { monthly_limit_usd: 200.00 }
    admin: { monthly_limit_usd: null }    # unlimited
```

Or override via env vars:
```bash
export BUDGETS__ROLES__ANALYST__MONTHLY_LIMIT_USD=100
```

Restart the agent for config changes to take effect.

## Run Tests

```bash
# Unit tests for cost tracking
make test -- -k "cost"

# Integration test (requires Postgres)
make test-int -- -k "cost"
```

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| No cost records in Postgres | `metadata_pool` not configured | Set `CHECKPOINTER__POSTGRES_URL` |
| All costs are 0.00 | LiteLLM pricing missing for model | Check `litellm.model_cost` for your model |
| Budget endpoint returns 503 | Postgres unreachable | Check `make health-full` |
| Perplexity costs are 0.00 | API response missing usage data | Check Perplexity API version; falls back to token-based |
| `execution.total_cost_usd` missing in Phoenix | Feature not enabled or finalize error | Check `budgets.enabled` config |
