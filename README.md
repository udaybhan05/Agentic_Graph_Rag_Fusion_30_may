# Retrieval Agent (Thinky)

Production agentic retrieval service built on LangGraph. Connects to one or more [agentic-knowledge-base](../agentic-knowledge-base) instances, performs hybrid retrieval (Weaviate vector + Neo4j graph) with Reciprocal Rank Fusion, and generates answers via LLMs (Vertex AI, OpenAI, Anthropic, and 100+ models via LiteLLM).

- **Streams over AG-UI / CopilotKit** — every turn ships tool calls and a filtered `PublicState` snapshot to the frontend.
- **Thinks in two tiers** — a cheap gate model classifies turns, a strong agent model reasons and calls tools, an independent judge model grounds the answer in parallel.
- **Retrieves from anywhere that matters** — domain KB (hybrid + RRF), personal documents, web, SQL, Cypher — all discoverable through one tool registry.

---

## Architecture

### Request → Response

```mermaid
flowchart LR
    Q([User query]) --> GW[FastAPI entry]
    GW --> GATE{Conversational gate}

    GATE -->|substantive| AGENT[Agent LLM]
    GATE -->|greeting| DIRECT[Direct response]

    AGENT -->|tool_calls| TE[Tool execution]
    TE --> REFLECT[/Reflect checkpoint/]
    REFLECT -->|budget OK| AGENT
    REFLECT -->|budget hit| FIN

    AGENT -->|final text| FIN[Finalize]
    DIRECT --> FIN
    FIN -.->|dispatch| JUDGE[Adaptive judge]
    JUDGE -.->|verdict| FIN
    FIN --> OUT([Answer + sources])

    classDef gate fill:#0f766e,color:#fff,stroke:#134e4a
    classDef agent fill:#1e40af,color:#fff,stroke:#1e3a8a
    classDef tool fill:#b45309,color:#fff,stroke:#92400e
    classDef ck fill:#6d28d9,color:#fff,stroke:#5b21b6
    classDef direct fill:#047857,color:#fff,stroke:#065f46
    classDef judge fill:#374151,color:#fff,stroke:#1f2937,stroke-dasharray:4 3
    classDef finalize fill:#c2410c,color:#fff,stroke:#9a3412

    class GATE gate
    class AGENT agent
    class TE tool
    class REFLECT ck
    class DIRECT direct
    class JUDGE judge
    class FIN finalize
```

| Node | Role |
|---|---|
| **FastAPI entry** | `/copilot` (SSE) · `/api/internal/query` (REST) |
| **Conversational gate** | Cheap structured classifier — substantive vs greeting |
| **Agent LLM** | Reasoning + `bind_tools` + final text |
| **Tool execution** | Parallel, two-phase capping |
| **Reflect checkpoint** | Deterministic — iteration guard + tool-result summary |
| **Direct response** | Plain completion for greetings / tool-less turns |
| **Finalize** | `ExecutionMeta` + Phoenix span attributes |
| **Adaptive judge** | Off-path — `JudgeVerdict` with confidence + grounding |

Three entry paths chosen by `route_entry` (`graph/retrieval_graph.py`):

| # | Path | When |
|---|---|---|
| 1 | `gate → agent → (tools → reflect → agent)* → finalize` | tools available and turn is substantive (common case) |
| 2 | `gate → direct_response → finalize` | tools available but turn is a greeting / acknowledgement |
| 3 | `direct_response → finalize` | caller sent an empty `tools` array (gate skipped) |

`reflect` has **no LLM call** — it collapses tool results into a summary for the next agent turn and enforces the iteration budget (`max_tool_iterations`, default 3). A dedicated `analyze_and_plan` tool is available when the agent wants to reason explicitly. The **adaptive judge** is its own LLM task running concurrently with `finalize`; it emits a typed `JudgeVerdict` (confidence + grounding + reasoning) with overflow re-fit and a cheaper `fallback_model` path so heavy turns don't lose the verdict.

### Tool layer — organised by capability, not by vendor

```mermaid
flowchart TB
    AG[Agent LLM]
    RES[(Typed tool results)]

    AG --> KN
    AG --> IN
    AG --> UX

    subgraph KN[Knowledge retrieval]
        direction LR
        DK[Domain KB]
        PR[Personal RAG]
        WS[Web search]
    end

    subgraph IN[Structured intelligence]
        direction LR
        SQ[SQL retrieval]
        GR[Graph Cypher]
    end

    subgraph UX[Reasoning and rendering]
        direction LR
        AP[analyze_and_plan]
        TH[think / clarify]
        MM[mermaid / date / currency]
    end

    KN --> RES
    IN --> RES
    UX --> RES
    RES --> AG

    classDef cap fill:#eff6ff,stroke:#2563eb,color:#1e3a5f
    classDef agent fill:#1e40af,color:#fff,stroke:#1e3a8a
    classDef sink fill:#fef3c7,stroke:#d97706,color:#78350f

    class KN,IN,UX cap
    class AG agent
    class RES sink
```

| Bucket | Tools | Returns |
|---|---|---|
| **Knowledge retrieval** | Domain KB (Weaviate + Neo4j → RRF) · Personal RAG · Tavily · Perplexity | Ranked document chunks |
| **Structured intelligence** | `sql_retrieval` (text-to-SQL) · `graph_search` (text-to-Cypher) | Tabular / graph rows |
| **Reasoning and rendering** | `analyze_and_plan` · `think` · `request_clarification` · `mermaid_chart` · `date_time` · `currency_converter` · `summarize` | Plans, diagrams, conversions |

All results flow into the typed result sink, which is capped, deduped and ranked before the agent sees it — so the reflect checkpoint always produces a fixed-budget summary regardless of how many tools fired in parallel.

Tools are registered in `configs/tools.yaml`, discovered via `GET /api/glass-box/tools`, and shipped to the client through the AG-UI contract. The agent sees a **single flat tool list**; the grouping above is just how the catalogue is organised mentally. Every tool returns structured, capped, deduplicated results so the reflect checkpoint can produce a fixed-budget summary regardless of how many tools fired in parallel.

### LLM entry points — four independent models

```mermaid
flowchart LR
    FB((generation.model))

    subgraph CALL[Per-turn LLM calls]
        direction TB
        G[gate_model]
        A[agent_model]
        D[direct_response_model]
        J[judge.model]
    end

    JFB((judge.fallback_model))

    FB -.->|unset| G
    FB -.->|unset| A
    FB -.->|unset| D
    FB -.->|unset| J
    J -.->|overflow / simple turn| JFB

    style G fill:#0f766e,color:#fff,stroke:#134e4a
    style A fill:#1e40af,color:#fff,stroke:#1e3a8a
    style D fill:#047857,color:#fff,stroke:#065f46
    style J fill:#374151,color:#fff,stroke:#1f2937
    style FB fill:#fef3c7,stroke:#d97706,color:#78350f
    style JFB fill:#fee2e2,stroke:#b91c1c,color:#7f1d1d
```

| Entry point | Role | Default model |
|---|---|---|
| `gate_model` | Cheap structured classifier — substantive vs greeting | Haiku 4.5 |
| `agent_model` | Reasoning, tool calls, final text | Sonnet 4.6 |
| `direct_response_model` | Plain completion for conversational turns | Haiku 4.5 |
| `judge.model` | Off-path grounding + confidence verdict | Gemini 2.5 Pro |
| `generation.model` | Global fallback when an entry point is unset | — |
| `judge.fallback_model` | Cheaper re-fit on overflow or single-tool simple turns | — |

All four entry points are configured independently in `configs/generation.yaml`. Defaults pair **Haiku 4.5** for the two cheap roles (gate, direct response) with **Sonnet 4.6** for the agent and planner, and **Gemini 2.5 Pro** for the judge so it stays on an independent provider for graceful degradation. Tool-local LLM calls (text-to-SQL, text-to-Cypher, summarize, analyze_and_plan) live inside their tools and are invisible to the graph — by design.

---

## Capability matrix

| Concern | Where it lives | Key knob |
|---|---|---|
| Routing & iteration budget | `graph/retrieval_graph.py::route_entry`, `should_continue` | `graph.max_tool_iterations` · `graph.recursion_limit` |
| Conversation memory (turn history) | `graph/checkpointer.py` | `CHECKPOINTER__BACKEND` = `memory` / `sqlite` / `postgres` |
| Cross-session user memory | `graph/cross_session_memory.py` + `graph/store.py` | `GRAPH__CROSS_SESSION_MEMORY__*` |
| Context budget per LLM call | `graph/distillation.py` | `graph.state_distillation.max_context_tokens` (default 50k) |
| Prompt caching | `generation/llm.py` | `generation.prompt_caching_enabled` (Anthropic `cache_control`) |
| Parallel tool execution | `graph/nodes/tool_node.py` | `graph.max_parallel_tool_calls` (default 25) |
| Judge overflow handling | `graph/nodes/judge.py` | `generation.judge.max_prompt_chars` · `fallback_model` |
| Per-request A/B | `agent_node`, `finalize_node` | `config.configurable.model_override` |
| Multi-KB routing | `core/instance_metadata.py` + `tools.yaml` | `TOOLS__DOMAINS__<NAME>__BASE_URL` |
| Online evaluation | `evaluation/online.py` | `ONLINE_EVAL__ENABLED` · `ONLINE_EVAL__SAMPLE_RATE` |

---

## Features

### Orchestration & reasoning
- **Lean ReAct** on native tool calling (`bind_tools`) with deterministic reflect checkpoints.
- **Conversational gate** — structured LLM classifier short-circuits greetings before the agent prompt loads.
- **Parallel adaptive judge** — typed confidence / grounding verdict running concurrently with finalize, with overflow re-fit and a cheaper `fallback_model` for heavy turns.
- **Per-request `model_override`** — drop any turn onto a different agent model for A/B testing without touching config.

### Retrieval & tools
- **Hybrid domain retrieval with RRF** — Weaviate (vector) + Neo4j (graph) fused per domain tool.
- **Multi-tool fan-out** — parallel execution within a round, two-phase result capping per tool.
- **Personal RAG** — user-uploaded documents via `personal-mini-rag`.
- **Web search** — Tavily + Perplexity variants (search, deep, extract, crawl, research, reason, ask).
- **SQL + Cypher** — text-to-SQL and text-to-Cypher delegated to AKB.
- **Utility tools** — mermaid, date/time, currency, summarize, analyze-and-plan, think, request-clarification.
- **Multi-KB routing** — department-aware access to multiple AKB instances behind a single agent.

### Context & memory
- **Conversation memory** — PostgreSQL / SQLite / in-memory checkpointers, hot-swappable via env.
- **Cross-session user memory** — LangGraph Store-backed preference persistence with deterministic extraction (no extra LLM call).
- **State distillation** — three-zone context compression (Hot/Warm/Cold) keeps every LLM invocation inside a token budget without losing history on the checkpointer.
- **Prompt caching** — Anthropic `cache_control` on the static agent prompt prefix saves ~90 % input-token cost on cache hits.

### Streaming & client surface
- **AG-UI / CopilotKit** — full protocol on `/copilot` with `PublicState` output filtering (only `query`, `messages`, `errors`, `execution_meta` leak to the client).
- **REST + debug endpoints** — `/api/internal/query`, `/debug`, `/analytics`, `/feedback`, `/conversations/export` (JSON / CSV).
- **Glass-box routes** — `/api/glass-box/tools`, `/threads/{id}/state` for integration tests and UI introspection.

### Observability & evaluation
- **Arize Phoenix** — auto-instrumentation for LangChain + LiteLLM + HTTPX, plus curated span attributes on every node (`execution.total_latency_ms`, `prompt_hash`, tool / model rollups).
- **Online eval** — per-query fire-and-forget hallucination / QA / relevance / faithfulness scoring, sampled by `ONLINE_EVAL__SAMPLE_RATE`.
- **Per-surface eval** — five LLM surfaces scored against golden fixtures (gate, agent tool decision, analyze_and_plan, finalize self-report, judge grounding).
- **Vertex AI PointwiseMetric** — layered scoring over per-surface results.
- **`eval_full.py` orchestrator** — 7-step pipeline (GCS → silver → gold → Phoenix upload → experiment → reports), with an optional `--with-surfaces` hook.

### Developer experience
- **UV + Make** — `make agent-real`, `make docker-dev`, `make health`, `make query`, `make stream`, `make phoenix-up`, auto-detect port.
- **Five YAML configs** split by concern (`settings`, `infra`, `generation`, `tools`, `evaluation`) with nested-env overrides via `__`.
- **Result pattern** (`Success | Failure`) everywhere on I/O paths — no silent exceptions in graph nodes.
- **Typed public state** — `PublicState` TypedDict is the single source of truth for the client contract.

---

## Quick Start

See [`docs/getting-started/quickstart.md`](docs/getting-started/quickstart.md) for detailed setup, [`docs/getting-started/local-docker-setup.md`](docs/getting-started/local-docker-setup.md) for multi-repo Docker, and [`docs/best-practices/copilotkit.md`](docs/best-practices/copilotkit.md) for frontend integration.

### Prerequisites
- Python 3.13+
- [UV](https://docs.astral.sh/uv/) package manager
- GCP credentials for Vertex AI (or API keys for OpenAI / Anthropic)

### Install

```bash
cd langgraph-retrieval-agents
uv sync
cp .env.example .env
```

### Configure

`.env` uses `__` as a nested delimiter matching the YAML config structure. Third-party SDKs keep flat names.

```bash
# Internal config — nested
GENERATION__MODEL=vertex_ai/gemini-2.5-flash
CHECKPOINTER__BACKEND=memory
TOOLS__DOMAINS__EMAGINE__BASE_URL=http://localhost:8000

# Third-party SDKs — flat
GOOGLE_CLOUD_PROJECT=your-gcp-project-id
TAVILY_API_KEY=tvly-...
```

YAML lives in `configs/settings.yaml`, `configs/infra.yaml`, `configs/generation.yaml`, `configs/tools.yaml`, `configs/evaluation.yaml`. See `.env.example` for every option.

### Run

```bash
make agent-real      # real KB on :8000
make docker-dev      # docker dev mode
make docker-prod     # docker prod (expects real KB)
```

`make` targets auto-detect a healthy local endpoint, so port remaps (e.g. `:8005`) need no edits.

- Interactive docs: `http://localhost:${AGENT_PORT:-8001}/docs`
- Health: `http://localhost:${AGENT_PORT:-8001}/api/internal/health`

### Query

```bash
curl -X POST "http://localhost:${AGENT_PORT:-8001}/api/internal/query" \
  -H "Content-Type: application/json" \
  -d '{"query": "What billing plans are available?"}'
```

Or as a library:

```python
from retrieval_agent.main import query
result = await query("What billing plans are available?")
print(result["answer"])
```

---

## Development

### Tests

```bash
uv run pytest tests/unit          # unit
uv run pytest                     # all (requires KB)
uv run pytest --cov=src/retrieval_agent
```

### Golden suite

```bash
uv run python scripts/golden_query_suite.py
uv run python scripts/golden_query_suite.py --output data/reports/golden-suite-latest.md
```

### Lint + format

```bash
uv run ruff check src/
uv run pyrefly check src/
uv run ruff format src/

uv run pre-commit install         # once
uv run pre-commit run --all-files
```

### Evaluation

```bash
make per-surface-eval             # full matrix (all surfaces × models × efforts)
make per-surface-eval-single SURFACE=agent_tool_decision
make per-surface-eval-fast        # quick smoke (1 model, low effort)
make per-surface-eval-matrix      # full matrix + Vertex AI scoring
make vertex-eval EVAL_RUN=latest
```

See [`docs/evaluation/pipeline-usage.md`](docs/evaluation/pipeline-usage.md) for the complete guide.

---

## Configuration Reference

Settings split by concern:

| File | Concern |
|---|---|
| `configs/settings.yaml` | Retrieval (Weaviate + Neo4j), fusion (RRF), KB connection |
| `configs/infra.yaml` | Checkpointer, rate limit, CORS, observability, retries, metadata pool, cross-session memory, state distillation, instance metadata |
| `configs/generation.yaml` | LLM entry points (gate, agent, direct_response, judge) + prompt caching |
| `configs/tools.yaml` | Tool registry + per-domain endpoints |
| `configs/evaluation.yaml` | Eval pipeline + online eval + acceptance gates |

Common settings:

| Setting | Description | Default |
|---|---|---|
| `tools.domains.emagine.base_url` | Emagine KB API URL | `http://localhost:8000` |
| `retrieval.weaviate.default_limit` | Max Weaviate results | `10` |
| `retrieval.weaviate.default_alpha` | Hybrid search balance (0=keyword, 1=vector) | `0.5` |
| `retrieval.neo4j.default_limit` | Max Neo4j results | `10` |
| `fusion.rrf_k` | RRF constant | `60` |
| `fusion.top_k` | Results after fusion | `10` |
| `generation.model` | Default LiteLLM model string | `vertex_ai/gemini-2.5-flash` |
| `generation.judge.model` | Adaptive judge model (independent) | `vertex_ai/gemini-2.5-pro` |
| `generation.judge.fallback_model` | Cheaper judge used on overflow / simple turns | `vertex_ai/gemini-2.5-flash` |
| `graph.max_tool_iterations` | Productive tool rounds per query | `3` |
| `graph.state_distillation.max_context_tokens` | Target LLM context budget | `50000` |

Environment overrides use `__` as delimiter:

```bash
GENERATION__MODEL=vertex_ai/gemini-2.5-flash
GENERATION__JUDGE__MODEL=vertex_ai/gemini-2.5-flash-lite
RETRIEVAL__WEAVIATE__DEFAULT_LIMIT=20
GRAPH__MAX_TOOL_ITERATIONS=5
```

---

## API Response Format

```python
{
    "answer": "Based on the context, billing plans include...",
    "sources": ["weaviate:chunk-123", "neo4j:node-456"],
    "tokens_used": 245,
    "latency_ms": 1523.4,
    "errors": [],
    "retrieval_counts": {
        "weaviate": 10,
        "neo4j": 8,
        "fused": 10
    }
}
```

Response header `X-Trace-ID` carries the Phoenix span ID for trace correlation.

---

## Documentation

| Topic | File |
|---|---|
| Architecture deep dive | [`docs/architecture/overview.md`](docs/architecture/overview.md) |
| Quick start | [`docs/getting-started/quickstart.md`](docs/getting-started/quickstart.md) |
| Local Docker setup | [`docs/getting-started/local-docker-setup.md`](docs/getting-started/local-docker-setup.md) |
| LangGraph patterns | [`docs/best-practices/langgraph.md`](docs/best-practices/langgraph.md) |
| Phoenix observability | [`docs/best-practices/phoenix.md`](docs/best-practices/phoenix.md) |
| AG-UI / CopilotKit | [`docs/best-practices/copilotkit.md`](docs/best-practices/copilotkit.md) |
| AG-UI protocol | [`docs/best-practices/ag-ui.md`](docs/best-practices/ag-ui.md) |
| Evaluation pipeline | [`docs/evaluation/pipeline-usage.md`](docs/evaluation/pipeline-usage.md) |
| Evaluation logic | [`docs/evaluation/evaluation-logic.md`](docs/evaluation/evaluation-logic.md) |
| Observability + eval guide | [`docs/observability/evaluation-guide.md`](docs/observability/evaluation-guide.md) |
| Instance metadata design | [`docs/architecture/instance-metadata.md`](docs/architecture/instance-metadata.md) |
| Platform architecture | [`docs/architecture/top-level-ignition.md`](docs/architecture/top-level-ignition.md) · [`docs/architecture/deep-ignition.md`](docs/architecture/deep-ignition.md) |
