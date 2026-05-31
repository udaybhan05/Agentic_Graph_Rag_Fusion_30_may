# Local Docker Setup (Runtime Overrides Only)

This guide runs the local integration stack **without creating or editing tracked files**
in any repo. Everything is done with base `docker-compose` files and runtime environment
overrides passed in commands.

```mermaid
flowchart LR
    subgraph Host["Host (macOS)"]
        GCP[("gcloud ADC ~/.config/gcloud")]
    end

    subgraph Dev["Local Docker stack"]
        IS["inference-service :8002"]
        DEX["document-extractor :8010"]
        AKB["AKB · hypercorn :8000"]
        PROXY["thinky-proxy :8001 (optional)"]
        LRA["retrieval-agent :8005 / :8001"]
    end

    subgraph UI["Frontend / BE"]
        GBFE["glass-box-fe"]
        GBBE["glass-box-be"]
    end

    GCP -.ADC mount.-> AKB
    AKB -->|embed / rerank| IS
    AKB -->|extract| DEX
    LRA -->|retrieve| PROXY
    PROXY --> AKB
    LRA -.direct (dev).-> AKB
    GBFE --> GBBE --> LRA

    style Host fill:#faf5ff,stroke:#7c3aed,color:#4c1d95
    style Dev fill:#eff6ff,stroke:#2563eb,color:#1e3a5f
    style UI fill:#ecfdf5,stroke:#059669,color:#064e3b
```

## Principles

- Do not add `docker-compose.override.yml` files.
- Do not edit tracked `Dockerfile`/`docker-compose.yml` for local-only needs.
- Use command-line env overrides for local runtime differences.
- Keep repos pullable (`git status` clean) while still running real integration.

## Prerequisites

- Docker Desktop running
- Repos cloned as siblings under `/Users/anmoljaiswal_m4pro/Documents/azure_repos`
- GCP ADC initialized on host:

```bash
gcloud auth application-default login
```

## Start Order (Step by Step)

### 1) Inference Service

```bash
cd /Users/anmoljaiswal_m4pro/Documents/azure_repos/inference-service
docker compose up -d --build
```

`DEEPBE_INFER_SECRET` must be set in the repo's `.env` (e.g.
`local-dev-infer-secret-2026`). This enables `X-DeepBE-Secret` header auth on
all protected endpoints (`/embed`, `/rerank`). AKB must send the same value
(step 3).

### 2) Document Extractor

```bash
cd /Users/anmoljaiswal_m4pro/Documents/azure_repos/document-extractor
docker compose -f docker-compose.yaml up -d --build
```

`DEEPBE_DOCEX_SECRET` must be set in the repo's `.env` (e.g.
`local-dev-infer-secret-2026`). This enables `X-DeepBE-Secret` header auth on
all extraction endpoints. AKB must send the same value (step 3). If the `.env`
file does not exist, copy from `.env.example` and set the secret.

### 3) AKB (base compose), then runtime-only HOME override

AKB base compose expects inference/doc-extractor on host ports via `host.docker.internal`,
which matches this setup (`8002` and `8010`).

```bash
cd /Users/anmoljaiswal_m4pro/Documents/azure_repos/agentic-knowledge-base

# Start infra + app with base compose
docker compose up -d --build

# Recreate only app container with runtime HOME override for ADC auto-discovery
docker compose stop app
docker compose rm -f app
docker compose run -d \
  --name ingestion_app_dev \
  --service-ports \
  -e HOME=/home/appuser \
  app /bin/sh -c '.venv/bin/hypercorn src.app.main:app --bind 0.0.0.0:8000 --workers ${HYPERCORN_WORKERS:-1}'
```

Why `HOME` is needed: ADC file is mounted at `/home/appuser/.config/gcloud`, and
Google SDK discovery uses `$HOME/.config/gcloud`. Default HOME in this image is
`/app`, so runtime `HOME=/home/appuser` aligns discovery without tracked file edits.

`DEEPBE_INFER_SECRET` must be set in AKB's `.env` to match the value in the
inference-service `.env` (step 1). AKB sends this as an `X-DeepBE-Secret` header
to the inference service. If missing or mismatched, inference-service rejects all
embed/rerank requests with 401, causing vector search to fail with a circuit
breaker error.

`DEEPBE_DOCEX_SECRET` must also be set in AKB's `.env` to match the value in the
document-extractor `.env` (step 2). AKB sends this as an `X-DeepBE-Secret`
header when submitting documents for extraction. If missing or mismatched,
document uploads fail with 401 ("Extractor error: Service error (401):
Unauthorized").

### 3b) Seed AKB with local data

After AKB is healthy, upload the bundled test datasets so SQL and KG queries
return real results. The zip files live in this repo under `.akb_zip_data/`.

```bash
cd /Users/anmoljaiswal_m4pro/Documents/azure_repos/langgraph-retrieval-agents

# Wait for AKB to be ready
until curl -sf http://localhost:8000/health > /dev/null 2>&1; do sleep 2; done
echo "AKB is healthy"

# Upload rate explorer data → populates SQL views (emagine_rates category)
curl -s -X POST http://localhost:8000/api/v1/documents/upload \
  -H "X-Correlation-ID: seed-rates" \
  -F "file=@.akb_zip_data/rate_explorer_export_20260309_110112 5.zip" \
  -F "documentCategory=emagine_rates" \
  -F "validFrom=2025-01-01" | python3 -c "import sys,json; d=json.load(sys.stdin); print(f'Rates: {d[\"processing_status\"]} (doc_id={d[\"document_id\"][:8]}...)')"

# Upload org chart data → populates Neo4j knowledge graph (emagine_org_chart category)
curl -s -X POST http://localhost:8000/api/v1/documents/upload \
  -H "X-Correlation-ID: seed-org" \
  -F "file=@.akb_zip_data/org_chart_20260310_124337 4.zip" \
  -F "documentCategory=emagine_org_chart" \
  -F "validFrom=2025-01-01" | python3 -c "import sys,json; d=json.load(sys.stdin); print(f'Org chart: {d[\"processing_status\"]} (doc_id={d[\"document_id\"][:8]}...)')"

# Wait for workflow processing to complete (typically < 5 seconds)
sleep 5

# Verify data is queryable
echo "SQL check:"
curl -s -X POST http://localhost:8000/api/v1/retrieval/sql-search \
  -H "Content-Type: application/json" \
  -H "X-Correlation-ID: seed-verify-sql" \
  -d '{"query": "Top 5 roles by avg rate in 2025", "max_rows": 5}' \
  | python3 -c "import sys,json; d=json.load(sys.stdin); print(f'  {d[\"metadata\"][\"total_results\"]} results via {d[\"metadata\"][\"resolution_path\"]}')"

echo "Graph check:"
curl -s -X POST http://localhost:8000/api/v1/retrieval/graph-search/cypher \
  -H "Content-Type: application/json" \
  -H "X-Correlation-ID: seed-verify-graph" \
  -d '{"cypher": "MATCH (e:Employee) RETURN count(e) as n"}' \
  | python3 -c "import sys,json; d=json.load(sys.stdin); print(f'  {d[\"results\"][0][\"raw_columns\"][\"n\"]} employees in graph')"
```

**What each file contains:**

| File | Category | Target | Contents |
|------|----------|--------|----------|
| `rate_explorer_export_*.zip` | `emagine_rates` | PostgreSQL SQL views | 17 CSVs: rate cards, countries, tech roles, role hierarchy, etc. |
| `org_chart_*.zip` | `emagine_org_chart` | Neo4j knowledge graph | 2 CSVs: employees (1,177) and teams/divisions |

**Note:** After a safe wipe (`docker compose down -v`), the DB volumes are
destroyed and data must be re-uploaded. Run this step again after every wipe.

### 4) Thinky Proxy (optional, for proxy-specific testing)

Skip this step if using direct-AKB mode in step 5 (recommended).

> **Config parity note:** The proxy's docker config (`config/config.docker.toml`)
> ships with `codegen_enabled = true`, which only registers explicitly whitelisted
> API groups as routes. The whitelist excludes `content_retrieval` and `kg_schema`,
> so retrieval/schema endpoints return 404. In K8s, the proxy uses
> `codegen_enabled = false` (catch-all mode) where all paths are forwarded.
>
> The commands below patch `config.docker.toml` at runtime via `sed` to flip
> `codegen_enabled` to `false`, matching K8s behavior — no tracked files are changed.

```bash
cd /Users/anmoljaiswal_m4pro/Documents/azure_repos/thinky-proxy

# 1. Generate a patched config at runtime (codegen_enabled toggled to false).
#    This writes to /tmp — no tracked files are touched.
sed 's/codegen_enabled = true/codegen_enabled = false/' \
  config/config.docker.toml > /tmp/thinky_proxy_local.toml

# 2. Build the image normally
docker compose build

# 3. Start with the patched config mounted over the default volume
docker compose up -d
docker compose stop thinky-proxy
docker compose rm -f thinky-proxy
docker compose run -d \
  --name thinky-proxy \
  --service-ports \
  -v "/tmp/thinky_proxy_local.toml:/app/config/config.toml:ro" \
  thinky-proxy
```

Why this is needed: `config.docker.toml` ships with `codegen_enabled = true`,
which only registers routes for whitelisted `proxy_api_groups` (excluding
`content_retrieval` and `kg_schema`). The `sed` command flips that single flag
to `false`, giving catch-all routing like K8s. Everything else (AKB instance
URLs from `akb_instances.docker.yaml`, proxy secret from `.env`, etc.) stays
unchanged. The generated file lives in `/tmp` and is not tracked by git.

### 5) LRA

**Direct AKB mode (recommended for local development):**

```bash
cd /Users/anmoljaiswal_m4pro/Documents/azure_repos/langgraph-retrieval-agents

AGENT_PORT=8005 \
TOOLS__DOMAINS__EMAGINE__BASE_URL=http://host.docker.internal:8000 \
KNOWLEDGE_BASE__BASE_URL=http://host.docker.internal:8000 \
docker compose --profile prod up -d retrieval-agent postgres
```

**Proxy-first mode (for proxy-specific testing):**

```bash
cd /Users/anmoljaiswal_m4pro/Documents/azure_repos/langgraph-retrieval-agents

AGENT_PORT=8005 \
TOOLS__DOMAINS__EMAGINE__BASE_URL=http://host.docker.internal:8001/proxy/akb/akb-emagine-default \
KNOWLEDGE_BASE__BASE_URL=http://host.docker.internal:8001/proxy/akb/akb-emagine-default \
KNOWLEDGE_BASE__PROXY_SECRET=your-proxy-secret-here \
docker compose --profile prod up -d retrieval-agent postgres
```

### 6) Optional: Glass-Box-BE

```bash
cd /Users/anmoljaiswal_m4pro/Documents/azure_repos/glass-box-be
docker compose up -d --build
```

### 7) Optional: Glass-Box-FE

This repo currently does not require a tracked compose file for the core AKB+LRA
integration. Run FE by the repo’s preferred local method when needed (for example,
native dev server).

## Validation

### Health checks

```bash
curl -sf http://localhost:8002/health   # inference
curl -sf http://localhost:8010/health   # document extractor
curl -sf http://localhost:8000/health   # AKB
curl -sf http://localhost:8001/health   # thinky-proxy (if running local proxy)
curl -sf http://localhost:8005/api/internal/health   # LRA (docker profile prod default here)
```

### End-to-end golden suite

```bash
cd /Users/anmoljaiswal_m4pro/Documents/azure_repos/langgraph-retrieval-agents
make golden-suite
```

Expected: `16/16 passed` (5 SQL + 5 Graph + 6 LRA).

**Note:** If SQL tests return `SKIP` with `unsupported_shape`, the AKB container's
GCP credentials have likely expired. Fix: run `gcloud auth application-default login`
on the host, then recreate the AKB container (`docker rm -f ingestion_app_dev` and
re-run step 3). The SQL template matcher uses Gemini LLM which requires valid ADC.

## Stop Commands

```bash
cd /Users/anmoljaiswal_m4pro/Documents/azure_repos/langgraph-retrieval-agents && docker compose down
cd /Users/anmoljaiswal_m4pro/Documents/azure_repos/agentic-knowledge-base && docker compose down
cd /Users/anmoljaiswal_m4pro/Documents/azure_repos/document-extractor && docker compose -f docker-compose.yaml down
cd /Users/anmoljaiswal_m4pro/Documents/azure_repos/inference-service && docker compose down
cd /Users/anmoljaiswal_m4pro/Documents/azure_repos/thinky-proxy && docker compose down
cd /Users/anmoljaiswal_m4pro/Documents/azure_repos/glass-box-be && docker compose down
```

## Cleanup & Rebuild

Several repos (LRA, document-extractor, AKB) use BuildKit cache mounts
(`--mount=type=cache,target=...`) in their Dockerfiles to persist download
caches (uv, pip, apt) across rebuilds. Preserving these caches saves 5-15
minutes per full rebuild. **Always prefer the safe wipe over the full nuke.**

### Safe wipe (recommended — preserves BuildKit cache)

Removes all project containers, volumes (DB data, model data), and networks.
BuildKit layer cache and download caches are untouched, so `--build` reuses
cached dependency layers.

```bash
REPOS_DIR=/Users/anmoljaiswal_m4pro/Documents/azure_repos

cd "$REPOS_DIR/langgraph-retrieval-agents" && docker compose --profile prod --profile dev down -v --remove-orphans
cd "$REPOS_DIR/agentic-knowledge-base"     && docker rm -f ingestion_app_dev 2>/dev/null; docker compose down -v --remove-orphans
cd "$REPOS_DIR/document-extractor"         && docker compose -f docker-compose.yaml down -v --remove-orphans
cd "$REPOS_DIR/inference-service"          && docker compose down -v --remove-orphans
cd "$REPOS_DIR/thinky-proxy"              && docker rm -f thinky-proxy 2>/dev/null; docker compose down -v --remove-orphans
cd "$REPOS_DIR/glass-box-be"              && docker compose down -v --remove-orphans

# Remove dangling images and stopped containers, but NOT build cache
docker system prune -f
```

After this, re-run the [Start Order](#start-order-step-by-step) with `--build`.
Dependency install steps will be near-instant thanks to cached layers.

### Full nuke (only when explicitly needed)

Destroys everything including BuildKit cache. This means the next `--build`
re-downloads all base images, system packages, Python packages, and ML models
from scratch (typically 15-30+ minutes for document-extractor alone).

**Only use this when:**
- Debugging a suspected corrupted cache layer
- Reclaiming disk space urgently
- Switching Docker Desktop versions / resetting the VM

```bash
# Stop everything first (same as safe wipe above), then:
docker system prune -af --volumes
docker builder prune -af
```

### What each flag destroys

| Command | Containers | Volumes (DB data) | Images | BuildKit cache |
|---|---|---|---|---|
| `docker compose down -v` | Yes | Yes | No | No |
| `docker system prune -f` | Stopped only | No | Dangling only | No |
| `docker system prune -af --volumes` | All | All | All | **Yes** |
| `docker builder prune -af` | No | No | No | **Yes** |

**Rule of thumb:** If someone says "wipe clean and rebuild", use the safe wipe.
Only escalate to full nuke if they explicitly say "including build cache" or
"from absolute scratch".

## Troubleshooting

### Vector search returns 500 / circuit breaker OPEN

AKB vector search fails with `Circuit breaker embedding_service is OPEN` when
`DEEPBE_INFER_SECRET` is not set on both the inference-service and AKB containers.

**Symptom chain:** AKB calls inference-service `/embed` without `X-DeepBE-Secret`
header -> inference-service returns 401 "Authentication not configured" -> AKB
circuit breaker opens after repeated failures -> all subsequent searches fail fast.

**Fix:** Set matching `DEEPBE_INFER_SECRET` on both containers at startup (steps 1
and 3 above). After restarting both, the circuit breaker resets automatically.

### Document upload fails with 401 Unauthorized

AKB document ingestion fails with `Extractor error: Service error (401):
Unauthorized` when `DEEPBE_DOCEX_SECRET` is missing or mismatched between the
AKB and document-extractor containers.

**Fix:** Set matching `DEEPBE_DOCEX_SECRET` in both repos' `.env` files (steps 2
and 3 above), then restart both containers.

### Retrieval tools return 404 through proxy

LRA retrieval tools call AKB endpoints under `/api/v1/retrieval/*` and
`/api/v1/schema/*`. These belong to the `content_retrieval` and `kg_schema` API
groups. The proxy's local docker config (`config/config.docker.toml`) uses
`codegen_enabled = true` with a `proxy_api_groups` whitelist that excludes both
groups, so the proxy never registers those routes and returns 404.

**Why K8s works:** The production config (`config.default.toml`) uses
`codegen_enabled = false`, which registers a catch-all route that forwards any
path — `proxy_api_groups` is irrelevant in that mode.

**Runtime fix (step 4 above):** Use `sed` to generate a patched TOML in `/tmp`
with `codegen_enabled = false`, then mount it over the default volume — no
tracked files are changed.

**Alternative fix options (in thinky-proxy repo, if upstream change is desired):**
- Set `codegen_enabled = false` in `config/config.docker.toml` to match production, or
- Add `"content_retrieval"` and `"kg_schema"` to `proxy_api_groups`

### KG Cypher generation hit token limit (local)

If graph queries fail with `graph_nl_to_cypher_generation_failed` and mention
`max_tokens length limit`, ensure you're running an image/version that includes
the uncapped structured-generation change in:

- `src/retrieval_agent/generation/llm.py`
- `src/retrieval_agent/tools/definitions/graph/graph_search.py`

Then restart LRA container:

```bash
cd /Users/anmoljaiswal_m4pro/Documents/azure_repos/langgraph-retrieval-agents
docker compose --profile prod up -d --build retrieval-agent
```

### AKB app container name conflict

If AKB recreate fails with a message that `/ingestion_app_dev` is already in use:

```bash
cd /Users/anmoljaiswal_m4pro/Documents/azure_repos/agentic-knowledge-base
docker rm -f ingestion_app_dev
docker compose up -d --build
docker compose stop app
docker compose rm -f app
docker compose run -d \
  --name ingestion_app_dev \
  --service-ports \
  -e HOME=/home/appuser \
  app /bin/sh -c '.venv/bin/hypercorn src.app.main:app --bind 0.0.0.0:8000 --workers ${HYPERCORN_WORKERS:-1}'
```

### Remote K8s parity triage (when SQL/KG fails after deploy)

If local works but deployed environment fails, verify deployment env drift first.

1) Confirm proxy-related env values on `retrieval-agents`:

```bash
PATH="/opt/homebrew/share/google-cloud-sdk/bin:$PATH" \
USE_GKE_GCLOUD_AUTH_PLUGIN=True \
kubectl -n ignition-internal get deploy retrieval-agents \
  -o jsonpath='{range .spec.template.spec.containers[0].env[*]}{.name}={.value}{"\n"}{end}' \
  | rg 'TOOLS__DOMAINS__EMAGINE__BASE_URL|KNOWLEDGE_BASE__BASE_URL|KNOWLEDGE_BASE__PROXY_SECRET'
```

Expected pattern:

- `TOOLS__DOMAINS__EMAGINE__BASE_URL=http://thinky-proxy.ignition-internal.svc.cluster.local:8001/proxy/akb/akb-emagine-default`
- `KNOWLEDGE_BASE__BASE_URL=http://thinky-proxy.ignition-internal.svc.cluster.local:8001/proxy/akb/akb-emagine-default`
- `KNOWLEDGE_BASE__PROXY_SECRET` present

2) If missing/wrong, re-apply env values:

```bash
PROXY_URL="http://thinky-proxy.ignition-internal.svc.cluster.local:8001/proxy/akb/akb-emagine-default"
PROXY_SECRET="$(kubectl -n ignition-internal get secret emagine-akb-secrets -o jsonpath='{.data.proxy-secret}' | base64 --decode)"

PATH="/opt/homebrew/share/google-cloud-sdk/bin:$PATH" \
USE_GKE_GCLOUD_AUTH_PLUGIN=True \
kubectl -n ignition-internal set env deploy/retrieval-agents \
  TOOLS__DOMAINS__EMAGINE__BASE_URL="$PROXY_URL" \
  KNOWLEDGE_BASE__BASE_URL="$PROXY_URL" \
  KNOWLEDGE_BASE__PROXY_SECRET="$PROXY_SECRET"
```

3) Watch rollout complete:

```bash
PATH="/opt/homebrew/share/google-cloud-sdk/bin:$PATH" \
USE_GKE_GCLOUD_AUTH_PLUGIN=True \
kubectl -n ignition-internal rollout status deploy/retrieval-agents
```

4) Symptom guidance:

- SQL tool `ConnectError` to `localhost` usually means base URL env drift.
- KG `graph_nl_to_cypher_generation_failed` with `max_tokens` text usually means old image/code version is still running.

## Git Hygiene (Recommended)

Before pulling updates across repos:

```bash
git status --porcelain
```

If local experiments exist, stash safely:

```bash
git stash push -u -m "local-runtime-experiment"
```

After testing, restore only if needed:

```bash
git stash list
git stash pop
```
