# Quick Start Guide

Get the Retrieval Agent running in minutes.

```mermaid
flowchart LR
    Start([Choose your setup]) --> MODE{Docker or native?}
    MODE -->|Docker| D1[make docker-dev]
    MODE -->|Native| N1[make agent-real]
    D1 --> H[make health]
    N1 --> H
    H --> Q[make query]
    Q --> OBS{Tracing?}
    OBS -->|yes| P1[make phoenix-up]
    OBS -->|no| DONE([Ready])
    P1 --> DONE

    style Start fill:#1e40af,color:#fff,stroke:#1e3a8a
    style DONE fill:#059669,color:#fff,stroke:#064e3b
    style D1 fill:#0284c7,color:#fff,stroke:#075985
    style N1 fill:#ea580c,color:#fff,stroke:#9a3412
    style P1 fill:#6d28d9,color:#fff,stroke:#5b21b6
```

---

## Prerequisites

1. **Python 3.13+** and **UV** installed
2. **Docker** (recommended) or local Python environment
3. **GCP credentials** for Vertex AI:
   ```bash
   gcloud auth application-default login
   ```

---

## Installation

```bash
cd langgraph-retrieval-agents
make install   # or: uv sync
```

---

## 🐳 Docker Mode (Recommended)

Production-like environment with PostgreSQL for conversation persistence.

### Start Everything

```bash
# Start: Agent + PostgreSQL
make docker-dev

# Start WITH Phoenix Observability (token/cost tracking)
make docker-dev-obs

# Check status
make docker-ps
```

> 💡 **With Observability**: Use `make docker-dev-obs` to include Phoenix tracing. View traces at http://localhost:6006

### Test It

```bash
# Health check
make health

# Send a query
make query

# Streaming response
make stream
```

These Make targets auto-resolve a healthy local LRA endpoint, so local port remaps
(for example `:8005` instead of `:8001`) do not require command edits.

### View Logs

```bash
make docker-logs
```

### Stop Everything

```bash
make docker-down      # Stop services
make docker-clean     # Stop + remove volumes
```

---

## 💻 Native Mode (Direct)

Faster iteration, runs directly on your machine. Uses in-memory storage (no persistence).

### Step 1: Ensure AKB is Running

Ensure AKB is healthy on `http://localhost:8000/health` before starting the agent.

### Step 2: Start Retrieval Agent

Open **Terminal 2**:

```bash
make agent-real
```

Expected output:
```
🤖 Starting Retrieval Agent (AKB + In-Memory DB)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Agent Port:       8005
Knowledge Base:   http://localhost:8000
API Docs:         http://localhost:8005/docs
...
INFO:     Application startup complete.
```

> The agent binds to `$AGENT_PORT` from the Makefile (default `8005`). The project uses `:8005` rather than `:8001` so a local dev run doesn't clash with older setups that hard-coded `:8001`. Override with `AGENT_PORT=8001 make agent-real` if needed.

### Step 3: Verify Health

Open **Terminal 3**:

```bash
# Quick health check
curl -s "http://localhost:${AGENT_PORT:-8005}/api/internal/health" | jq .
```

Expected: All services `"healthy"`

### Step 4: Test Knowledge Query

```bash
curl -s -X POST "http://localhost:${AGENT_PORT:-8005}/api/internal/query" \
  -H "Content-Type: application/json" \
  -d '{"query": "What billing plans are available?"}' | jq .
```

Expected: Answer with one or more sources and non-zero retrieval metadata.

### Step 5: Test Greeting (Skip Retrieval)

```bash
curl -s -X POST "http://localhost:${AGENT_PORT:-8005}/api/internal/query" \
  -H "Content-Type: application/json" \
  -d '{"query": "Hello!"}' | jq .
```

Expected: A direct response where the agent may skip retrieval for greetings.

### Step 6: Test Multi-Turn Conversation

```bash
# First query - saves conversation
CONV_ID=$(curl -s -X POST "http://localhost:${AGENT_PORT:-8005}/api/internal/query" \
  -H "Content-Type: application/json" \
  -d '{"query": "What billing plans are available?"}' | jq -r '.conversation_id')

echo "Conversation ID: $CONV_ID"

# Follow-up - uses history for context
curl -s -X POST "http://localhost:${AGENT_PORT:-8005}/api/internal/query" \
  -H "Content-Type: application/json" \
  -d "{\"query\": \"Tell me more about the premium one\", \"conversation_id\": \"$CONV_ID\"}" | jq .
```

Expected: Query enriched with context (e.g., "details about the Premium billing plan")

### Step 7: Test Streaming (AG-UI)

Streaming is handled via the AG-UI protocol at `POST /copilot`. Use the CopilotKit frontend or the AG-UI test script:

```bash
uv run python scripts/test_agui_integration.py
```

For interactive streaming chat:

```bash
make chat
```

### Step 8: Stop Services

```bash
make stop          # Stop all native servers
# Or stop individually:
make stop-agent    # Stop agent only
```

---

## API Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/internal/query` | POST | Execute retrieval query |
| `/api/internal/query/debug` | POST | Debug trace (development) |
| `/api/internal/health` | GET | Health check |
| `/api/internal/health?check_llm=true` | GET | Health check with LLM validation |
| `/api/internal/config` | GET | Current configuration |
| `/api/internal/conversations` | GET | List conversation history |
| `/api/glass-box/tools` | GET | Available tools for frontend |
| `/api/glass-box/threads/{id}/state` | GET | Thread state (LangGraph format) |
| `/copilot` | POST | AG-UI streaming endpoint (SSE) |
| `/copilot/health` | GET | CopilotKit health check |
| `/docs` | GET | Interactive Swagger UI |

---

## Query Examples

### Basic Query

```bash
curl -X POST "http://localhost:${AGENT_PORT:-8005}/api/internal/query" \
  -H "Content-Type: application/json" \
  -d '{"query": "What billing plans are available?"}'
```

### With Conversation ID (Multi-turn)

```bash
curl -X POST "http://localhost:${AGENT_PORT:-8005}/api/internal/query" \
  -H "Content-Type: application/json" \
  -d '{
    "query": "What billing plans are available?",
    "conversation_id": "user-123-session-1"
  }'

# Follow-up (remembers context)
curl -X POST "http://localhost:${AGENT_PORT:-8005}/api/internal/query" \
  -H "Content-Type: application/json" \
  -d '{
    "query": "Which one is cheapest?",
    "conversation_id": "user-123-session-1"
  }'
```

### With Custom Options

```bash
curl -X POST "http://localhost:${AGENT_PORT:-8005}/api/internal/query" \
  -H "Content-Type: application/json" \
  -d '{
    "query": "What billing plan does Client X use?",
    "limit": 5,
    "alpha": 0.7,
    "retrieval_sources": ["weaviate", "neo4j"],
    "include_sources": true
  }'
```

### With User Context (Multi-KB Routing)

```bash
curl -X POST "http://localhost:${AGENT_PORT:-8005}/api/internal/query" \
  -H "Content-Type: application/json" \
  -d '{
    "query": "What is the liability cap in our contracts?",
    "user_context": {
      "user_id": "user-123",
      "department": "legal_dept",
      "role": "user"
    }
  }'
```

### With Explicit Data Sources

```bash
curl -X POST "http://localhost:${AGENT_PORT:-8005}/api/internal/query" \
  -H "Content-Type: application/json" \
  -d '{
    "query": "Compare contract terms with bid proposals",
    "data_source_ids": ["legal", "bids"]
  }'
```

### Streaming Response (AG-UI)

Streaming is provided via the AG-UI protocol at `POST /copilot`. Use the CopilotKit frontend or the interactive chat:

```bash
make chat
```

---

## Configuration

### Environment Variables

Internal config uses `__` as nested delimiter (matching `configs/*.yaml` structure):

| Variable | Default | Description |
|----------|---------|-------------|
| `GENERATION__MODEL` | `vertex_ai/gemini-2.5-flash` | LLM model (LiteLLM format) |
| `GENERATION__GOOGLE__PROJECT` | - | GCP project for Vertex AI |
| `CHECKPOINTER__BACKEND` | `memory` | Conversation storage: memory, sqlite, postgres |
| `TOOLS__DOMAINS__EMAGINE__BASE_URL` | `http://localhost:8000` | AKB base URL (direct or via proxy) |
| `KNOWLEDGE_BASE__PROXY_SECRET` | (empty) | X-Proxy-Secret for thinky-proxy auth |
| `OBSERVABILITY__ENDPOINT` | `http://localhost:6006/v1/traces` | Phoenix collector URL |

Third-party SDK variables (kept flat — read directly by external libraries):

| Variable | Description |
|----------|-------------|
| `GOOGLE_CLOUD_PROJECT` | GCP project (used by Google Cloud SDK) |
| `TAVILY_API_KEY` | Tavily web search API key |

### AKB Routing (Direct vs Proxy)

The agent connects to AKB (Agentic Knowledge Base) for retrieval. Two modes:

**Direct (local dev)** — agent calls AKB directly, no auth needed:
```bash
TOOLS__DOMAINS__EMAGINE__BASE_URL=http://localhost:8000
```

**Via Thinky-Proxy (staging/production)** — agent calls the proxy, which adds `X-DeepBE-Secret` and forwards to AKB:
```bash
TOOLS__DOMAINS__EMAGINE__BASE_URL=http://proxy:8001/proxy/akb/akb-emagine-default
KNOWLEDGE_BASE__PROXY_SECRET=your-proxy-secret
```

The proxy URL format is `http://{proxy_host}:{port}/proxy/akb/{instance_id}`. Instance IDs are defined in the proxy's `config/akb_instances.yaml`. The `KnowledgeBaseClient` automatically injects the `X-Proxy-Secret` header when `proxy_secret` is non-empty.

All API paths (`/api/v1/retrieval/vector-search`, `/api/v1/kg-schema/domains`, etc.) append correctly to either base URL.

### Config File

Edit `configs/settings.yaml`:

```yaml
tools:
  domains:
    emagine:
      base_url: "http://localhost:8000"
  timeout_seconds: 30

generation:
  model: "vertex_ai/gemini-2.5-flash"
  temperature: 0.1
  google:
    project: "your-gcp-project"
    location: "europe-west4"

fusion:
  strategy: "rrf"
  top_k: 10

checkpointer:
  backend: "memory"  # memory, sqlite, postgres
```

---

## 🔍 Debugging & Observability

### Debug Endpoint (Built-in, Free)

Get full step-by-step execution trace:

```bash
curl -s -X POST "http://localhost:${AGENT_PORT:-8005}/api/internal/query/debug" \
  -H "Content-Type: application/json" \
  -d '{"query": "What billing plans are available?"}' | jq .
```

**Response:**
```json
{
  "conversation_id": "conv-abc123",
  "query": "What billing plans are available?",
  "steps": [
    {"step": 1, "type": "task", "node_name": "agent", "input": {...}},
    {"step": 1, "type": "task_result", "node_name": "agent", "result": {...}},
    {"step": 2, "type": "task", "node_name": "tools", ...},
    {"step": 3, "type": "task", "node_name": "reflect", ...},
    ...
  ],
  "final_answer": "There are three billing plans...",
  "total_steps": 12,
  "total_latency_ms": 2543.21,
  "errors": []
}
```

This uses LangGraph's native `stream_mode="debug"` - completely free, no external dependencies.

### Phoenix (Self-Hosted Tracing)

For persistent trace history with a web UI, use Phoenix (open-source, Elastic License 2.0).

Phoenix is simpler than alternatives - single container, no external databases required.

#### 1. Start Phoenix

```bash
# Using make (recommended)
make phoenix-up

# Check status
make phoenix-status

# Access UI
open http://localhost:6006
```

#### 2. Configure Agent

```bash
export OBSERVABILITY__ENDPOINT="http://localhost:6006/v1/traces"
export OBSERVABILITY__PROJECT_NAME="retrieval-agent"
```

#### 3. Start Agent

```bash
make agent-real
make query
```

#### 4. View Traces

Open http://localhost:6006 to see:
- Full execution timeline
- Token usage per step
- Input/output for each node
- User & session grouping
- Span-level annotations

See [best_practices/PHOENIX_BEST_PRACTICES.md](../best-practices/phoenix.md) for full details.

---

## Troubleshooting

### "Generation failed: 503 Reauthentication needed"

```bash
gcloud auth application-default login
```

### "Connection refused" on knowledge-base

```bash
# Check services are running
make status

# Docker mode
make docker-ps

# Native mode - check processes
ps aux | grep -E "uvicorn"
```

### Check LLM connectivity

```bash
make check-llm
```

### Docker containers not starting

```bash
# View logs
make docker-logs

# Restart fresh
make docker-clean
make docker-dev
```

---

## Comparison: Docker vs Native

| Aspect | 🐳 Docker | 💻 Native |
|--------|-----------|-----------|
| Setup | `make docker-dev` | 2 terminals |
| Persistence | PostgreSQL ✅ | In-memory ❌ |
| Production-like | Yes | No |
| Iteration speed | Slower (rebuild) | Faster (hot reload) |
| Use case | Testing, demo | Development |

---

## Make Commands Reference

```bash
make help   # Show all commands
```

Key commands:

| Command | Description |
|---------|-------------|
| `make docker-dev` | Start Docker stack |
| `make docker-down` | Stop Docker stack |
| `make agent-real` | Start agent (native) |
| `make query` | Test query |
| `make stream` | Test streaming |
| `make chat` | Interactive CLI chat |
| `make health` | Health check |
| `make check-llm` | Validate LLM setup |
| `make status` | Show all service status |
