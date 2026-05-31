# Observability, Metrics & Evaluation Guide

> Complete reference for the tracing, evaluation, and quality monitoring system in LangGraph Retrieval Agent (Thinky).

---

## Table of Contents

1. [Architecture Overview](#1-architecture-overview)
2. [Observability Setup](#2-observability-setup)
3. [What Gets Traced](#3-what-gets-traced)
4. [Phoenix Integration](#4-phoenix-integration)
5. [Evaluation System](#5-evaluation-system)
6. [Golden Query Suite (CI)](#6-golden-query-suite-ci)
7. [Configuration Reference](#7-configuration-reference)
8. [Data Flow Diagrams](#8-data-flow-diagrams)
9. [Troubleshooting & Gotchas](#9-troubleshooting--gotchas)

---

## 1. Architecture Overview

```mermaid
flowchart TB
    subgraph Phoenix["Phoenix (port 6006)"]
        T[("Traces · OTEL")]
        A[("Annotations · REST")]
        M[UI · Metrics]
    end

    subgraph LRA["Retrieval Agent (port 8001)"]
        F[FastAPI root span]
        G["gate → agent → / (tools → reflect → agent)*"]
        Fin["Finalize + judge / (KPI span attrs)"]
        Online["Online eval / hallucination · QA · faithfulness / fire-and-forget"]
        F --> G --> Fin
        Fin -.sample.-> Online
    end

    AKB[("AKB (port 8000) · Weaviate + Neo4j")]

    F -->|OTLP /v1/traces| T
    G -->|span attrs| T
    Fin -->|KPI attrs| T
    Online -->|client.spans.annotate| A
    G -->|HTTP| AKB

    style Phoenix fill:#eff6ff,stroke:#2563eb,color:#1e3a5f
    style LRA fill:#faf5ff,stroke:#7c3aed,color:#4c1d95
    style Online fill:#0f766e,color:#fff,stroke:#134e4a
    style Fin fill:#b45309,color:#fff,stroke:#92400e
```

### Component Summary

| Component | Location | Purpose |
|---|---|---|
| **Tracing init** | `observability/client.py` | OTEL setup, auto-instrumentation, span filtering |
| **Span attributes** | `observability/attributes.py` | Custom KPI and retrieval attributes |
| **Annotations** | `observability/span_annotations.py` | Write eval scores back to Phoenix |
| **Online eval** | `evaluation/online.py` | Per-query quality scoring (fire-and-forget) |
| **Batch eval** | `evaluation/batch_runner.py` | CLI-driven bulk evaluation pipeline |
| **Evaluators** | `evaluation/evaluators/` | Phoenix LLM-as-Judge (hallucination, QA, relevance) |
| **RAGAS metrics** | `evaluation/metrics/` | faithfulness, answer_relevancy |
| **Golden suite** | `scripts/golden_query_suite.py` | CI validation (15 checks + acceptance gates) |
| **Config** | `configs/infra.yaml`, `configs/evaluation.yaml` | All settings, overridable via env vars |

---

## 2. Observability Setup

### Initialization

Tracing starts in the FastAPI lifespan (`server.py`) via `register_tracing()`:

```python
# server.py — lifespan manager
@asynccontextmanager
async def lifespan(_app: FastAPI):
    register_tracing(
        hide_inputs=not settings.observability.trace_content,
        hide_outputs=not settings.observability.trace_content,
    )
    yield
    flush()
    shutdown()
```

`register_tracing()` (`observability/client.py`) performs:

1. **Availability check** — verifies Phoenix + OTEL packages are installed
2. **Phoenix reachability** — socket-level health check (disables tracing if unreachable)
3. **TracerProvider creation** — with `openinference.project.name` resource tag
4. **Span processor** — `BatchSpanProcessor` (prod) or `SimpleSpanProcessor` (dev)
5. **Filtering exporter** — wraps OTLP exporter to drop noisy spans
6. **Auto-instrumentation** — patches LangChain, LiteLLM, HTTPX, FastAPI

### Auto-Instrumentation

| Instrumentor | Library | What It Captures |
|---|---|---|
| `LangChainInstrumentor` | LangChain / LangGraph | LLM calls, chains, tool invocations, graph nodes |
| `LiteLLMInstrumentor` | LiteLLM | Token counts, model metadata, costs |
| `HTTPXClientInstrumentor` | HTTPX | Outbound HTTP calls to AKB |
| `FastAPIInstrumentor` | FastAPI | Root request spans (excludes health endpoints) |

### Span Filtering (3-Layer)

Noisy ASGI lifecycle and HTTPX spans are filtered before export:

| Layer | Strategy | Examples Filtered |
|---|---|---|
| **Exact match** | Lowercase name in set | `http send`, `http receive`, `http.send`, `http.receive` |
| **Suffix match** | Ends with (leading space) | `GET /api/v1/query http send` |
| **HTTP prefix** | Starts with method+scheme | `post http://localhost:8000/...`, `get https://...` |

Implementation: `_FilteringSpanExporter` wraps the OTLP exporter, drops matching spans, forwards the rest.

### Privacy Controls

Controlled by `observability.trace_content` in `configs/infra.yaml`:

| Setting | Behavior |
|---|---|
| `true` (dev default) | Full inputs/outputs logged — LLM prompts, tool results, documents |
| `false` (prod) | Only metadata — no PII, no document content in traces |

---

## 3. What Gets Traced

### Trace-Producing Endpoints

| Endpoint | Used By | Protocol |
|---|---|---|
| `POST /api/internal/query` | Backend services, CLI (`make query`, `make chat --sync`), golden suite | JSON request/response |
| `POST /copilot` | Frontend (CopilotKit), CLI (`make chat`) | AG-UI / SSE streaming |

All other endpoints (health, config, conversations) do **not** produce meaningful traces.

### Span Kinds

| Span Kind | Source | Example |
|---|---|---|
| `UNKNOWN` | FastAPI root span | `POST /api/internal/query` |
| `CHAIN` | LangGraph nodes | `agent`, `tools`, `reflect`, `finalize` |
| `LLM` | LiteLLM model calls | `litellm.acompletion` |
| `TOOL` | LangChain tool execution | `emagine_search`, `neo4j_search` |
| `RETRIEVER` | `@retriever` decorator | `weaviate-hybrid-search` |

### KPI Span Attributes (Finalize Node)

The `finalize` node computes and sets 14 attributes on each trace, filterable in Phoenix UI:

**Execution metrics:**

| Attribute | Type | Description |
|---|---|---|
| `execution.total_latency_ms` | int | Total query wall time |
| `execution.retrieval_latency_ms` | int | Tool execution time |
| `execution.generation_latency_ms` | int | LLM generation time |
| `execution.input_tokens` | int | Total input tokens (all LLM calls) |
| `execution.output_tokens` | int | Total output tokens |
| `execution.tool_rounds` | int | Number of tool iteration rounds |
| `execution.tool_sequence` | str (JSON) | `["emagine_search", "neo4j_search"]` |
| `execution.tool_error_count` | int | ToolMessages with `status="error"` |
| `execution.llm_timeout_occurred` | bool | Whether an LLM timeout was detected |
| `execution.confidence` | str | `"high"` / `"medium"` / `"low"` / `"unknown"` / `"unavailable"` |
| `execution.confidence_score` | float | 0.0–1.0 numeric confidence |

**Config metadata:**

| Attribute | Type | Description |
|---|---|---|
| `config.model_id` | str | e.g. `vertex_ai/gemini-2.5-flash` |
| `config.prompt_hash` | str | SHA-256 of rendered system prompt (first 8 hex chars) |
| `config.settings_hash` | str | SHA-256 of `model_id|temperature` (first 8 hex chars) |

### Trace Context Propagation

Set on the root span via `with_trace_context()`:

```python
async with with_trace_context(
    user_id="user-abc",
    session_id="conv-123",
    tags=["env:prod", "dept:legal"],
    metadata={"department": "legal"},
):
    result = await graph.ainvoke(state)
```

| Attribute | Convention | Purpose |
|---|---|---|
| `session.id` | OpenInference | Groups traces by conversation in Phoenix Sessions view |
| `user.id` | OpenInference | User analytics and filtering |
| `tag.tags` | OpenInference | Searchable labels (e.g., `ci:golden-suite`) |
| `metadata` | OpenInference | Arbitrary key-value pairs |

---

## 4. Phoenix Integration

### Client Setup

Thread-safe singleton in `observability/span_annotations.py`:

```python
from phoenix.client import Client

client = Client(base_url="http://localhost:6006")   # NOT endpoint=

client.spans.add_span_annotation(span_id=..., ...)  # NOT client.annotations.*
client.spans.get_span_annotations(span_ids=[...], project_identifier="...")
```

### Annotation Types

Five annotation types are written to Phoenix:

| Annotation | Source | Requires Contexts |
|---|---|---|
| `hallucination` | Phoenix LLM-as-Judge | Yes |
| `qa` | Phoenix LLM-as-Judge | Yes |
| `relevance` | Phoenix LLM-as-Judge | Yes |
| `faithfulness` | RAGAS | Yes |
| `answer_relevancy` | RAGAS | No (question + answer only) |

Each annotation includes: `score` (0.0–1.0), `label`, `explanation`, `metadata` (model, latency, timestamp).

### Project Routing

| Context | Phoenix Project | How |
|---|---|---|
| Normal agent operation | `retrieval-agent` | Default `OBSERVABILITY__PROJECT_NAME` |
| Batch evaluation script | `retrieval-agent-eval` | `register_tracing(project_name=...)` |
| Golden suite orchestration | `retrieval-agent-eval` | Script calls `register_tracing()` |
| Golden suite agent traces | `retrieval-agent` | Separate process, tagged `ci:golden-suite` |

---

## 5. Evaluation System

### 5a. Online Evaluation (Per-Query)

**Pattern**: Fire-and-forget background task after each query completes.

```
Query completes → sample_rate gate → extract RAGSample → run evaluators → log annotations
```

**Key behaviors:**
- **Sampling**: `random() < sample_rate` — configurable from 0.0 (off) to 1.0 (every query)
- **Concurrency**: Bounded by `asyncio.Semaphore(online_eval.concurrency)` (default: 3)
- **Isolation**: All evaluator LLM calls wrapped in `suppress_tracing()` to prevent eval spans from polluting the production Phoenix project
- **Factory caching**: `_FactoryCache` reuses `EvaluatorFactory` and `MetricFactory` across requests
- **Never blocks**: Runs via `BackgroundTaskManager.create_task()`
- **Never crashes**: All exceptions caught and logged

**Triggered from both endpoints:**
- `/api/internal/query` — extracts sample from `final_state` after `graph.ainvoke()`
- `/copilot` — extracts from LangGraph checkpoint after streaming completes

### 5b. Batch Evaluation (CLI)

Run manually for reporting:

```bash
uv run python scripts/run_batch_evaluation.py
uv run python scripts/run_batch_evaluation.py --hours 48 --evaluators hallucination,qa
```

**Pipeline:**

```
TraceFetcher                    EvaluatorFactory / MetricFactory
    │                                      │
    │  fetch_traces(start, end)            │  create_all([...])
    │  ├─ Query 1: root spans             │
    │  │  → question, answer              │
    │  └─ Query 2: TOOL/RETRIEVER         │
    │     → retrieved_contexts            │
    ▼                                      ▼
 list[RAGSample]  ─────────▶  BatchRunner.run_on_samples()
                                    │
                                    │  concurrent evaluator/metric execution
                                    ▼
                              list[EvaluationResult]
                                    │
                                    │  ResultLogger.log_results_batch()
                                    ▼
                              Phoenix Annotations
```

### 5c. Evaluators & Metrics

**Phoenix LLM-as-Judge Evaluators** (`evaluation/evaluators/`):

| Evaluator | What It Measures | Score Interpretation |
|---|---|---|
| `hallucination` | Are claims grounded in retrieved context? | 1.0 = fully grounded, 0.0 = hallucinated |
| `qa` | Is the answer correct and complete? | 1.0 = correct, 0.0 = incorrect |
| `relevance` | Is the answer relevant to the question? | 1.0 = relevant, 0.0 = irrelevant |

**RAGAS Metrics** (`evaluation/metrics/`):

| Metric | What It Measures | Requires |
|---|---|---|
| `faithfulness` | Fraction of claims supported by context | answer + retrieved_contexts |
| `answer_relevancy` | Semantic relevance of answer to question | question + answer only |
| `context_precision` | Precision of retrieved contexts | reference_contexts (ground truth) |
| `context_recall` | Recall of retrieved contexts | reference_contexts (ground truth) |

**Input Requirements:**

| Field | hallucination | qa | relevance | faithfulness | answer_relevancy |
|---|---|---|---|---|---|
| question | Required | Required | Required | - | Required |
| answer | Required | Required | Required | Required | Required |
| retrieved_contexts | Required | Required | Required | Required | - |
| reference_answer | - | - | - | - | - |

---

## 6. Golden Query Suite (CI)

### Structure

15 end-to-end checks organized in 3 groups:

| Group | Count | Target | Checks |
|---|---|---|---|
| **SQL** | 5 | AKB `/api/v1/retrieval/sql-search` | Top roles, countries, skills by seniority |
| **Graph** | 5 | AKB `/api/v1/retrieval/graph-search/cypher` | Employee/department/team/relationship counts |
| **LRA** | 5 | LRA `/api/internal/query` | Full agentic RAG queries |

### Acceptance Gates

Configured in `configs/evaluation.yaml`:

| Gate | Default | Description |
|---|---|---|
| `golden_pass_ratio_min` | 1.0 | All checks must pass (100%) |
| `lra_p95_latency_ms_max` | 55000 | P95 latency for LRA queries (CPU local) |
| `confidence_coverage_min` | 0.8 | 80% of LRA responses must have confidence != "unavailable" |

### Running

```bash
make golden-suite                    # Default: AKB on :8000, LRA auto-detected
make golden-suite AKB_BASE_URL=...   # Custom AKB URL
```

### CI Trace Isolation

- Suite orchestration → `retrieval-agent-eval` project (script calls `register_tracing()`)
- Agent traces → `retrieval-agent` project (separate process), tagged `ci:golden-suite`
- Filter in Phoenix UI via `user.id = golden-suite` or tag

---

## 7. Configuration Reference

### Observability (`configs/infra.yaml`)

| Config Key | Env Override | Default | Description |
|---|---|---|---|
| `observability.enabled` | `OBSERVABILITY__ENABLED` | `true` | Enable/disable tracing |
| `observability.endpoint` | `OBSERVABILITY__ENDPOINT` | `http://localhost:6006/v1/traces` | OTLP HTTP endpoint |
| `observability.project_name` | `OBSERVABILITY__PROJECT_NAME` | `retrieval-agent` | Phoenix project name |
| `observability.batch` | `OBSERVABILITY__BATCH` | `true` | Use BatchSpanProcessor |
| `observability.trace_content` | `OBSERVABILITY__TRACE_CONTENT` | `true` | Log full inputs/outputs (dev) |

### Evaluation (`configs/evaluation.yaml`)

| Config Key | Env Override | Default | Description |
|---|---|---|---|
| `online_eval.enabled` | `ONLINE_EVAL__ENABLED` | `false` | Enable per-query evaluation |
| `online_eval.sample_rate` | `ONLINE_EVAL__SAMPLE_RATE` | `1.0` | Fraction of queries to evaluate |
| `online_eval.concurrency` | `ONLINE_EVAL__CONCURRENCY` | `3` | Max concurrent evaluator tasks |
| `online_eval.model` | `ONLINE_EVAL__MODEL` | `""` (inherit) | LLM for evaluation |
| `pipeline.model` | `PIPELINE__MODEL` / `LLM_MODEL` | `vertex_ai/gemini-2.5-flash` | Default evaluation model |
| `pipeline.concurrency` | `PIPELINE__CONCURRENCY` | `10` | Batch eval concurrency |
| `pipeline.timeout_seconds` | `PIPELINE__TIMEOUT_SECONDS` | `120` | Per-evaluator timeout |
| `metrics.phoenix` | - | `[hallucination, qa, relevance]` | Phoenix evaluators to run |
| `metrics.ragas` | - | `[faithfulness, answer_relevancy]` | RAGAS metrics to run |

**Priority**: Environment variables > YAML configs > Pydantic defaults. Use `__` as nested delimiter.

---

## 8. Data Flow Diagrams

### Online Evaluation Flow

```mermaid
flowchart TB
    POST["POST /api/internal/query or /copilot"] --> CAP["Capture span_id / must run before ainvoke() / (OTEL context displacement)"]
    CAP --> INV["graph.ainvoke(state, config) / gate → agent → (tools → reflect)* → finalize"]
    INV --> EXTRACT["Extract RAGSample"]
    EXTRACT --> FF{"random() &lt; sample_rate?"}
    FF -->|no| SKIP[skip]
    FF -->|yes — fire-and-forget| SUP["suppress_tracing()"]

    subgraph Scoring["Parallel scoring (judge LLM)"]
        H[hallucination]
        Q[qa]
        R[relevance]
        Fa[faithfulness]
        AR[answer_relevancy]
    end

    SUP --> Scoring
    Scoring --> LOG["ResultLogger / → Phoenix annotations"]

    style CAP fill:#b45309,color:#fff,stroke:#92400e
    style INV fill:#1e40af,color:#fff,stroke:#1e3a8a
    style SUP fill:#0f766e,color:#fff,stroke:#134e4a
    style LOG fill:#6d28d9,color:#fff,stroke:#5b21b6
```

### Batch Evaluation Flow

```mermaid
flowchart TB
    CLI["$ uv run python scripts/run_batch_evaluation.py --hours 24"] --> REG["register_tracing(project_name='retrieval-agent-eval')"]
    REG --> BR[BatchRunner config]
    BR --> TF["TraceFetcher.fetch_traces(start, end)"]

    subgraph Fetch["Two-query context extraction"]
        Q1["Query 1: root spans"]
        Q2["Query 2: TOOL + RETRIEVER spans"]
    end

    TF --> Fetch
    BR --> EF["EvaluatorFactory.create_all / hallucination · qa · relevance"]
    BR --> MF["MetricFactory.create_all / faithfulness · answer_relevancy"]
    Fetch --> RUN["run_on_samples(samples) / semaphore-bounded concurrency"]
    EF --> RUN
    MF --> RUN
    RUN --> RES[list EvaluationResult]
    RES --> LOG["ResultLogger.log_results_batch()"]
    LOG --> PHX[("Phoenix · span annotations on root spans")]

    style BR fill:#1e40af,color:#fff,stroke:#1e3a8a
    style Fetch fill:#fff7ed,stroke:#c2410c,color:#7c2d12
    style RUN fill:#0f766e,color:#fff,stroke:#134e4a
    style PHX fill:#6d28d9,color:#fff,stroke:#5b21b6
```

Fetch details:

| Query | Node | What it reads |
|---|---|---|
| 1 | Root spans | `question ← input.value`, `answer ← output.value` |
| 2 | TOOL + RETRIEVER spans | `retrieved_contexts` — `extract_contexts()` handles `[{content}]`, `{results:[{content}]}`, and JSON-string `{results: …}` shapes |

The `EXTRACT` step produces a `RAGSample` with:
- `question` ← `request.query`
- `answer` ← `final_state` (last AI message)
- `contexts` ← `ToolMessages` for the turn
- `span_id` ← captured before `ainvoke` to survive OTEL context displacement

### Phoenix Annotation Schema

```mermaid
flowchart LR
    Root["Root Span / POST /api/internal/query"]

    subgraph A1["Annotation: hallucination"]
        A1s["score: 0.85"]
        A1l["label: factual"]
        A1e["explanation"]
        A1k["annotator_kind: LLM"]
        A1m["metadata: / display_name · score_interpretation / model_used · latency_ms · evaluated_at"]
    end

    subgraph A2["Annotation: faithfulness"]
        A2s["score: 0.92"]
        A2l["label: faithful"]
    end

    subgraph A3["Annotation: answer_relevancy"]
        A3s["score: 0.88"]
    end

    Root --> A1
    Root --> A2
    Root --> A3

    style Root fill:#1e40af,color:#fff,stroke:#1e3a8a
    style A1 fill:#eff6ff,stroke:#2563eb,color:#1e3a5f
    style A2 fill:#ecfdf5,stroke:#059669,color:#064e3b
    style A3 fill:#fef3c7,stroke:#d97706,color:#78350f
```

---

## 9. Troubleshooting & Gotchas

### No traces appearing in Phoenix

| Symptom | Cause | Fix |
|---|---|---|
| No traces at all | Observability packages not installed | Run `uv sync` (packages are now in core deps) |
| No traces at all | Phoenix not running | Run `make phoenix-up`, verify with `make phoenix-status` |
| No traces at all | Agent started before Phoenix | Restart agent after Phoenix is healthy |
| No traces at all | Agent not restarted after config change | Restart agent to pick up new `.env` / YAML |
| Traces exist but no LRA traces | `X-Correlation-ID` header missing | Add header or add endpoint to exempt list |

### span_id is None after graph execution

**Cause**: LangGraph's OpenTelemetry instrumentor displaces the FastAPI root span from the async context during `ainvoke()`.

**Fix**: Always capture `span_id = get_current_span_id()` **before** calling `graph.ainvoke()` or `graph.astream_events()`.

```python
# Correct
span_id = get_current_span_id()     # ← BEFORE
result = await graph.ainvoke(...)

# Wrong
result = await graph.ainvoke(...)
span_id = get_current_span_id()     # ← Returns None!
```

### Phoenix client API errors

```python
# Wrong (legacy patterns)
client = Client(endpoint="...")                     # Use base_url=
client.annotations.add_annotation(...)             # API does not exist
client.annotations.get_annotations_by_span_id()   # API does not exist

# Correct
client = Client(base_url="http://localhost:6006")
client.spans.add_span_annotation(span_id=..., ...)
client.spans.get_span_annotations(span_ids=[...], project_identifier="...")
```

### RAGAS llm_factory crash

**Cause**: `llm_factory()` requires an instructor-wrapped client, not raw litellm.

```python
# Wrong
from ragas.llms import llm_factory
llm = llm_factory(model="vertex_ai/gemini-2.5-flash")

# Correct
import instructor, litellm
client = instructor.from_litellm(litellm.acompletion)
llm = llm_factory(model="vertex_ai/gemini-2.5-flash", provider="litellm")
```

### Root spans are span_kind=UNKNOWN

FastAPI root spans are `UNKNOWN` (HTTP spans), not `CHAIN`. The evaluation config must accept all kinds:

```yaml
# configs/evaluation.yaml
pipeline:
  trace_fetcher:
    required_span_kinds: []    # Accept all span kinds
```

### Online eval spans polluting production project

All evaluator LLM calls must be wrapped in `suppress_tracing()`:

```python
from retrieval_agent.observability.decorators import suppress_tracing

with suppress_tracing():
    result = await evaluator.evaluate(sample)
    await logger.log_results_batch(results)   # Also suppress logging!
```

---

## File Reference

| Category | Files |
|---|---|
| **Observability core** | `observability/client.py`, `observability/config.py`, `observability/__init__.py` |
| **Attributes & spans** | `observability/attributes.py`, `observability/spans.py`, `observability/retriever.py` |
| **Decorators & context** | `observability/decorators.py` |
| **Annotations** | `observability/span_annotations.py`, `observability/url_utils.py` |
| **Evaluation engine** | `evaluation/online.py`, `evaluation/batch_runner.py`, `evaluation/config.py` |
| **Evaluators** | `evaluation/evaluators/base.py`, `evaluation/evaluators/hallucination.py`, etc. |
| **RAGAS metrics** | `evaluation/metrics/base.py`, `evaluation/metrics/faithfulness.py`, etc. |
| **Data & logging** | `evaluation/data_model.py`, `evaluation/result_logger.py`, `evaluation/trace_fetcher.py`, `evaluation/context_utils.py` |
| **Graph nodes** | `graph/nodes/finalize.py` (KPI attrs), `graph/nodes/agent.py`, `graph/nodes/tool_node.py` |
| **API routes** | `api/routes/query.py`, `api/routes/copilot.py` |
| **Server** | `server.py` (lifespan, middleware) |
| **Config** | `configs/infra.yaml`, `configs/evaluation.yaml` |
| **Scripts** | `scripts/golden_query_suite.py`, `scripts/run_batch_evaluation.py` |
