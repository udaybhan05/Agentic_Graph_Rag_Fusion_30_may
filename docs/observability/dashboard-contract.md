# Analytics Dashboard Contract

This document defines the analytics API contract for dashboard integration.

## Backend Flow

- `langgraph-retrieval-agents` persists run-level analytics into `conversation_metadata.metadata.analytics.runs`.
- `langgraph-retrieval-agents` exposes aggregated analytics at `GET /api/internal/analytics`.
- `glass-box-be` relays this data at `GET /api/agent/analytics` (frontend should call this endpoint).

## Combined Architecture Flow (Detailed)

```mermaid
flowchart LR
    subgraph FE["glass-box-fe"]
        FE_CHAT["Chat UI"]
        FE_DASH["Analytics Dashboard"]
    end

    subgraph BE["glass-box-be"]
        BE_AGENT["/api/agent · SSE proxy"]
        BE_ANALYTICS["/api/agent/analytics · REST relay"]
        BE_AUTH["JWT + role scoping"]
    end

    subgraph LRA["langgraph-retrieval-agents"]
        LRA_COPILOT["/copilot · AG-UI stream"]
        LRA_FINALIZE["finalize node builds execution_meta"]
        LRA_UPSERT["_upsert_conversation_metadata"]
        LRA_API["/api/internal/analytics"]
    end

    subgraph PG["PostgreSQL"]
        META[("conversation_metadata / metadata.analytics.runs[] / metadata.analytics.last_execution_meta")]
    end

    FE_CHAT -->|POST /api/agent| BE_AGENT
    BE_AGENT --> BE_AUTH
    BE_AGENT -->|POST /copilot| LRA_COPILOT
    LRA_COPILOT --> LRA_FINALIZE
    LRA_FINALIZE -->|execution_meta in state| LRA_UPSERT
    LRA_UPSERT -->|INSERT / UPDATE JSONB| META
    LRA_COPILOT -->|SSE events| BE_AGENT
    BE_AGENT -->|SSE to UI| FE_CHAT

    FE_DASH -->|GET /api/agent/analytics| BE_ANALYTICS
    BE_ANALYTICS --> BE_AUTH
    BE_ANALYTICS -->|GET /api/internal/analytics| LRA_API
    LRA_API -->|aggregate JSONB runs by time/user| META
    LRA_API -->|summary + breakdowns + timeline| BE_ANALYTICS
    BE_ANALYTICS -->|dashboard payload| FE_DASH

    style FE fill:#eff6ff,stroke:#2563eb,color:#1e3a5f
    style BE fill:#fff7ed,stroke:#c2410c,color:#7c2d12
    style LRA fill:#ecfdf5,stroke:#059669,color:#064e3b
    style PG fill:#faf5ff,stroke:#7c3aed,color:#4c1d95
```

```mermaid
sequenceDiagram
    participant FE as glass-box-fe
    participant BE as glass-box-be
    participant LRA as retrieval-agent
    participant DB as Postgres

    Note over FE,DB: A) Chat execution path (produces analytics)
    FE->>BE: POST /api/agent (threadId, runId, messages, tools, context, state)
    BE->>LRA: POST /copilot (AG-UI stream)
    LRA->>LRA: Graph run + finalize node computes execution_meta
    LRA->>DB: Upsert conversation_metadata.metadata.analytics.runs[]
    LRA-->>BE: SSE stream (tokens/events)
    BE-->>FE: SSE stream (chat response)

    Note over FE,DB: B) Dashboard query path (reads analytics)
    FE->>BE: GET /api/agent/analytics?hours=&bucketMinutes=
    BE->>BE: JWT auth + role/user scoping
    BE->>LRA: GET /api/internal/analytics?user_id=&hours=&bucket_minutes=
    LRA->>DB: SQL + JSONB aggregation (summary/breakdowns/timeline)
    DB-->>LRA: Aggregated result set
    LRA-->>BE: Analytics payload
    BE-->>FE: Analytics payload for widgets/charts
```

## Frontend Endpoint

Use `glass-box-fe` to call:

`GET /api/agent/analytics`

### Query Params

- `hours` (optional, integer): window size. Default `24`.
- `bucketMinutes` (optional, integer): timeline bucket size. Default `60`.
- `userId` (optional, string): only used for admin users.

For non-admin users, backend automatically scopes analytics to the authenticated user.

## Response Shape

```json
{
  "hours": 24,
  "bucket_minutes": 60,
  "generated_at": "2026-04-01T14:00:00Z",
  "summary": {
    "total_runs": 120,
    "active_conversations": 37,
    "active_users": 12,
    "success_rate": 0.93,
    "error_runs": 8,
    "avg_latency_ms": 14250.2,
    "p95_latency_ms": 28420.1,
    "avg_tokens": 1850.4,
    "total_tokens": 222048,
    "avg_confidence_score": 0.74,
    "avg_tool_rounds": 1.8,
    "avg_source_count": 3.1,
    "total_cost_usd": 0.47,
    "avg_cost_per_request_usd": 0.0039,
    "cost_tracked_requests": 120
  },
  "confidence_breakdown": [
    { "key": "high", "count": 30, "percentage": 25.0 },
    { "key": "medium", "count": 65, "percentage": 54.2 }
  ],
  "intent_breakdown": [
    { "key": "domain_search", "count": 90, "percentage": 75.0 },
    { "key": "general", "count": 30, "percentage": 25.0 }
  ],
  "model_breakdown": [
    { "key": "vertex_ai/gemini-3-flash-preview", "count": 120, "percentage": 100.0 }
  ],
  "timeline": [
    {
      "bucket_start": "2026-04-01T10:00:00+00:00",
      "runs": 15,
      "avg_latency_ms": 12800.1,
      "p95_latency_ms": 24310.8,
      "avg_confidence_score": 0.79,
      "total_tokens": 25100,
      "cost_usd": 0.012
    }
  ],
  "cost_by_provider": [
    { "label": "vertex_ai", "cost_usd": 0.35, "invocation_count": 200, "pct_of_total": 74.5 },
    { "label": "perplexity", "cost_usd": 0.12, "invocation_count": 30, "pct_of_total": 25.5 }
  ],
  "cost_by_model": [
    { "label": "vertex_ai/claude-sonnet-4-6", "cost_usd": 0.28, "invocation_count": 100, "pct_of_total": 59.6 },
    { "label": "vertex_ai/claude-haiku-4-5", "cost_usd": 0.07, "invocation_count": 120, "pct_of_total": 14.9 }
  ],
  "cost_by_node": [
    { "label": "agent", "cost_usd": 0.30, "invocation_count": 120, "pct_of_total": 63.8 },
    { "label": "tool", "cost_usd": 0.10, "invocation_count": 30, "pct_of_total": 21.3 },
    { "label": "gate", "cost_usd": 0.04, "invocation_count": 120, "pct_of_total": 8.5 },
    { "label": "judge", "cost_usd": 0.02, "invocation_count": 60, "pct_of_total": 4.3 },
    { "label": "direct_response", "cost_usd": 0.01, "invocation_count": 30, "pct_of_total": 2.1 }
  ]
}
```

## FE Mapping Guidance

- KPI cards: `summary.*` values. Include `total_cost_usd` (format as currency) and `avg_cost_per_request_usd`.
- Confidence donut: `confidence_breakdown`.
- Intent donut/bar: `intent_breakdown`.
- Model usage bar: `model_breakdown`.
- Timeline chart (selectable metric): `timeline`.
- Cost by provider donut: `cost_by_provider[].pct_of_total` with `label` (e.g. vertex_ai vs perplexity).
- Cost by model ranked bar: `cost_by_model[]` sorted by `cost_usd` DESC — which models cost the most.
- Cost by node ranked bar: `cost_by_node[]` — gate vs agent vs judge vs tool vs direct_response. Shows which graph step drives cost.
- Per-user budget: separate endpoint `GET /api/glass-box/budget?user_id=&role=` returns spend vs budget limit with breakdown.

Recommended timeline metric toggles:

- `avg_latency_ms`
- `p95_latency_ms`
- `runs`
- `total_tokens`
- `avg_confidence_score`
- `cost_usd`

## Notes

- This API is designed for dashboard analytics and is queryable without iterating all threads.
- Data source is persisted run history in Postgres JSONB (`conversation_metadata`).
- No frontend Mermaid changes are required for this analytics API integration.
