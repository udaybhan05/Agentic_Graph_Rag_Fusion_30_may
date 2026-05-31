# Instance Metadata Store — Design Decisions

## Overview

The Instance Metadata Store caches metadata from AKB (Agentic Knowledge Base)
instances in-memory so tools can access categories, KG schemas, and
relational schemas without per-request HTTP calls. Static data loads once at
startup; dynamic data refreshes on a configurable timer
(`infra.yaml → instance_metadata.dynamic_refresh_interval_seconds`, default 15
min).

## Architecture

```mermaid
flowchart TB
    subgraph Startup["Agent Startup · server.py lifespan"]
        S1["1. Read enabled domains from tools.yaml (base_url per domain)"]
        S2["2. Deduplicate base_urls (multiple domains may share one AKB)"]
        S3["3. For each unique base_url, fetch static + dynamic metadata"]
        S4["4. Start background asyncio task for dynamic refresh"]
        S1 --> S2 --> S3 --> S4
    end

    Startup -->|"X-Proxy-Secret"| PROXY["Thinky-Proxy"]
    PROXY -->|"X-DeepBE-Secret"| AKB[("AKB · Weaviate + Neo4j")]

    Startup -.optional direct.-> AKB

    style Startup fill:#eff6ff,stroke:#2563eb,color:#1e3a5f
    style PROXY fill:#fff7ed,stroke:#c2410c,color:#7c2d12
    style AKB fill:#ecfdf5,stroke:#059669,color:#064e3b
```

**Lookup at request time**

```mermaid
flowchart LR
    Tool["tool call — e.g. weaviate_search"] --> Store[("Instance Metadata Store (process-local cache)")]
    Store -->|hit| Fast["< 1 ms"]
    Store -->|miss / stale| Refresh["background refresher task"]
    Refresh --> PROXY["proxy / AKB"]
    PROXY --> Store

    style Store fill:#1e40af,color:#fff,stroke:#1e3a8a
    style Fast fill:#059669,color:#fff,stroke:#064e3b
    style PROXY fill:#fff7ed,stroke:#c2410c,color:#7c2d12
```

## Design Decisions

### D1: In-Memory Singleton (not Redis, not AppContext)

**Decision:** Module-level singleton accessed via `get_metadata_store()`.

**Rationale:**

- Marian explicitly said simple in-memory cache is sufficient.
- No external dependency (Redis) needed — data is small and read-heavy.
- Module-level singleton (same pattern as `get_settings()`) is simpler than
threading through `AppContext`, which would require changing the graph's
`context_schema` and touching every node.
- Tools already import freely from `core/` — no DI plumbing needed.

**Trade-off:** Lost on restart. Acceptable because static data reloads in
seconds and dynamic data has a 15-min refresh window anyway.

### D2: Keyed by base_url (not domain name, not instance_id)

**Decision:** The store keys entries by `base_url` from `tools.yaml`.

**Rationale:**

- `base_url` is the only identifier the agent has for an AKB instance.
- Multiple domain tools (legal, bids, contracts) can share one `base_url` —
they share one metadata entry automatically (deduplication in `initialize()`).
- `instance_id` is a thinky-proxy concept embedded in the URL path when routing
through the proxy. Extracting it would couple the store to proxy URL patterns.
- When routing changes (direct → proxy), only the `base_url` value in YAML
changes — no code changes needed.

### D3: Proxy Routing via Env Var Override (not code)

**Decision:** Keep `tools.yaml` base URLs pointing to AKB directly. Override
via environment variables per deployment.

**Rationale:**

- Routing is a deployment concern, not application logic.
- `TOOLS__DOMAINS__LEGAL__BASE_URL=http://proxy:8001/proxy/akb/akb-emagine-default`
overrides the YAML value. Zero code change.
- The `KnowledgeBaseClient` already uses `base_url` as prefix — all paths
(`/api/v1/retrieval/vector-search`, `/api/v1/kg-schema/domains`, etc.)
append correctly whether the base is direct or proxy.
- `X-Proxy-Secret` header is added automatically when `proxy_secret` is set.

### D4: Proxy Auth via X-Proxy-Secret (header injection)

**Decision:** `KnowledgeBaseClient._request_with_retry()` injects
`X-Proxy-Secret` from `knowledge_base.proxy_secret` config on every request.

**Rationale:**

- Thinky-proxy requires `X-Proxy-Secret` on all proxy routes.
- The proxy then adds `X-DeepBE-Secret` before forwarding to AKB.
- Injecting in `_request_with_retry` means all client methods (search,
metadata, health) get the header automatically — no per-method changes.
- Empty `proxy_secret` (default) means no header is sent — works for
direct-to-AKB in local dev.

### D5: Static vs Dynamic Split

**Decision:** Two separate data structures (`StaticData`, `DynamicData`).

**Rationale:**

- Marian's requirement: static loads once, dynamic refreshes on a timer.
- Separating them means the refresh loop only touches `DynamicData`, no
risk of corrupting static data during concurrent access.
- Aligns with Kamil's upcoming two-endpoint design on AKB.

### D6: Configurable Fail-on-Init (default: warn and continue)

**Decision:** `fail_on_init_error: false` in `infra.yaml`.

**Rationale:**

- In local dev, AKB may not be running when the agent starts.
- In production, metadata should be required — set `fail_on_init_error: true`.
- Tools work without metadata — they just don't have cached schemas. No crash.

### D7: Background Refresh as asyncio.Task (not APScheduler)

**Decision:** Simple `asyncio.create_task` + `asyncio.sleep` loop.

**Rationale:**

- One timer, one interval, no cron expressions needed.
- No external dependency (APScheduler, Celery).
- Follows the pattern used by AKB's `WorkflowEngine` background loop.
- Cancelled cleanly in `shutdown()` via `task.cancel()`.
- Future callback/webhook support can be added alongside the timer without
replacing it.

### D8: Unified Schema Endpoints (Kamil's API)

**Decision:** Replaced the old per-domain KG schema calls with unified
`/api/v1/schema/static` and `/api/v1/schema/dynamic` endpoints.

**Rationale:**

- AKB now exposes two unified endpoints: `/api/v1/schema/static` (graph
ontology, relational schemas, vector config) and `/api/v1/schema/dynamic`
(live Neo4j metadata, vector stats).
- `KnowledgeBaseClient` exposes `get_static_schema()` and
`get_dynamic_schema()` methods.

### D9: Failed Dynamic Refresh Preserves Cache

**Decision:** `_fetch_dynamic()` returns `None` on failure instead of an
empty `DynamicData`. Callers preserve existing cached data when `None` is
returned.

**Rationale:**

- A transient network error should not wipe out valid cached metadata.
- Tools continue using the last known good data until the next successful
refresh.
- `zip(..., strict=True)` in `refresh_all_dynamic` catches any length
mismatches between URLs and results immediately.

## Extension Points

### When Callback/Webhook Is Implemented

1. Add a `POST /api/internal/metadata/refresh` endpoint on the agent.
2. AKB calls this after document ingestion into the graph.
3. The endpoint calls `store.refresh_all_dynamic()`.
4. The timer continues as a safety net for missed callbacks.

### Text-to-SQL Tool (Korvin)

1. New tool reads `store.get_relational_schema(base_url, category)`.
2. TOON schema is passed as LLM context for SQL generation.
3. Generated SQL is executed via a new AKB endpoint (read-only).

## File Map

```
src/retrieval_agent/
├── core/
│   ├── instance_metadata.py   # InstanceMetadataStore singleton
│   │                          # get_categories, get_static_graph, get_static_relational,
│   │                          # get_static_vector, get_dynamic_graph, get_dynamic_vector
│   ├── http_client.py         # get_categories, get_static_schema, get_dynamic_schema
│   └── config.py              # InstanceMetadataConfig, proxy_secret
├── server.py                  # Lifespan: initialize + shutdown
├── api/
│   └── dependencies.py        # Cleanup: reset_metadata_store
configs/
├── infra.yaml                 # instance_metadata section
└── settings.yaml              # proxy_secret
```

