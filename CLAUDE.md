# Claude Code Guide: Retrieval Agent (Thinky)

> **For Claude Code**: Concise, authoritative guide to this codebase. See the [Documentation Index](#documentation-index) for deep dives.

---

## Project Overview

Production agentic RAG service. Connects to one or more AKB (Agentic Knowledge Base) instances, performs hybrid retrieval (Weaviate vector + Neo4j graph) with Reciprocal Rank Fusion, and generates answers via LLMs (Vertex AI, OpenAI, Anthropic). Supports multi-turn conversations, AG-UI streaming (CopilotKit/SSE), cross-session user memory (LangGraph Store), context-budgeted history distillation, an adaptive parallel judge for confidence/grounding, and a batch + online evaluation pipeline backed by Arize Phoenix.

## Tech Stack

| Layer | Library | Version |
|---|---|---|
| Orchestration | LangGraph | 1.0+ |
| LLM interface | LiteLLM | 1.83+ |
| Structured output | Instructor | 1.14+ |
| API | FastAPI | 0.115+ |
| HTTP client | HTTPX (HTTP/2) | 0.27+ |
| Streaming | SSE-Starlette | 2.0+ |
| Tracing | Arize Phoenix | 12.0+ |
| Logging | Structlog | 24.0+ |
| Language | Python | 3.13+ |

---

## Architecture

### Request flow

```mermaid
flowchart LR
    C[Client] -->|SSE| COP["POST /copilot"]
    C -->|REST| REST["POST /api/internal/query"]
    COP & REST --> GRAPH["LangGraph StateGraph / output_schema = PublicState"]

    GRAPH --> GATE{conversational_gate}
    GATE -->|substantive| AGENT[agent]
    GATE -->|conversational| DIRECT[direct_response]

    AGENT -->|tool_calls| TOOLS[tools]
    TOOLS --> REFLECT[reflect]
    REFLECT --> AGENT
    AGENT -->|final text| FIN[finalize]
    DIRECT --> FIN

    FIN -.parallel.-> J[adaptive judge]
    J -.verdict.-> FIN
    FIN --> END((END))

    style GATE fill:#0f766e,color:#fff,stroke:#134e4a
    style AGENT fill:#1e40af,color:#fff,stroke:#1e3a8a
    style TOOLS fill:#b45309,color:#fff,stroke:#92400e
    style REFLECT fill:#6d28d9,color:#fff,stroke:#5b21b6
    style DIRECT fill:#047857,color:#fff,stroke:#065f46
    style J fill:#374151,color:#fff,stroke:#1f2937,stroke-dasharray:4 3
```

Three entry paths, chosen by `route_entry` (`graph/retrieval_graph.py`):

| # | Path | Trigger |
|---|---|---|
| 1 | `gate → agent → (tools → reflect → agent)* → finalize` | tools enabled + substantive (common case) |
| 2 | `gate → direct_response → finalize` | tools enabled + pure greeting/ack |
| 3 | `direct_response → finalize` | caller sent empty tools array (gate skipped) |

### Graph nodes

| Node | File | Purpose |
|---|---|---|
| `conversational_gate` | `graph/nodes/conversational_gate.py` | Structured LLM classifier. Routes pure greetings to `direct_response`, everything else to `agent`. Spec 020 extended the same Haiku call to also classify the turn's **tool lane** (`LLM_ONLY`/`INTERNAL`/`HYBRID`/`EXTERNAL`/`UNDETERMINED`) using live AKB vocabulary as context; lane fields populate `state.turn_intent`. Feature gated by `graph.turn_intent.flag_state` (default `disabled`). |
| `agent` | `graph/nodes/agent.py` | LLM with `bind_tools()`. Emits tool calls or final text. Supports `model_override` for per-request A/B testing. |
| `tools` | `graph/nodes/tool_node.py` | Parallel tool execution with two-phase result capping and AG-UI tool-call events. Spec 020 adds a deterministic lane-alignment verifier that runs before each batch: on a HYBRID lane mismatch it short-circuits (returns a corrective `SystemMessage` and skips execution, consuming one recovery round); other lane mismatches emit advisory messages; `advisory_downgraded` fires when a required paradigm is not bound in the request. |
| `reflect` | `graph/nodes/reflect.py` | **Deterministic** checkpoint between tool rounds (iteration guard + tool-result summary). No LLM call. |
| `direct_response` | `graph/nodes/direct_response.py` | Plain LLM completion when no tools are bound, or when the gate classifies the turn as conversational. |
| `finalize` | `graph/nodes/finalize.py` | Builds `ExecutionMeta`, writes Phoenix span attributes, dispatches the parallel judge, reconciles judge verdict on completion. |
| `judge` | `graph/nodes/judge.py` | **Off-path** adaptive judge. Separate LLM call, runs concurrently with `finalize`. Primary source for `confidence` / `grounding` / `reasoning` in `ExecutionMeta`. Has overflow re-fit logic and an optional cheaper `fallback_model`. |

Graph budget and termination are enforced by `should_continue` in `graph/retrieval_graph.py`:

- `graph.recursion_limit` (default 50) — hard LangGraph step cap.
- `graph.max_tool_iterations` (default 3) — productive tool rounds before we force `finalize`.
- `graph.max_parallel_tool_calls` (default 25) — safety cap per round.
- `graph.zero_cost_tools` (default `["analyze_and_plan"]`) — tools exempt from the iteration budget.
- `graph.turn_intent.flag_state` (default `disabled`) — spec 020 rollout flag: `disabled | shadow | guided | enforced`. Controls both the extended gate classifier and the lane-alignment verifier. See `specs/020-tool-lane-selection/rollout.md`.

### LLM entry points

Three on-path, one off-path — all configurable independently in `configs/generation.yaml`:

| Entry point | Role | Typical model profile |
|---|---|---|
| `gate_model` | Cheap structured classification | Fast/small (e.g. Haiku 4.5) |
| `agent_model` | Reasoning, tool calls, final answer | Strong reasoner (e.g. Sonnet 4.6 / Gemini 2.5 Pro) |
| `direct_response_model` | Plain completion for greetings and tool-less paths | Fast/small |
| `judge.model` | Adaptive grounding/confidence judge (parallel) | Independent provider from `agent_model` for graceful degradation; `fallback_model` kicks in on overflow/timeout |

Each falls back to the top-level `generation.model` when unset. The judge has its own `enabled` flag, `timeout_ms`, `max_prompt_chars`, `max_chars_per_tool_result`, `fallback_model`, and `downgrade_on_simple_turns` controls — see `configs/generation.yaml`.

### Cross-cutting capabilities

**Cross-session user memory** (`graph/cross_session_memory.py` + `graph/store.py`).
Deterministic (non-LLM) preference extraction from user messages (currency, response format, "forget my X"). Persisted via LangGraph Store — Memory backend by default, Postgres when `CHECKPOINTER__BACKEND=postgres` (override with `GRAPH__CROSS_SESSION_MEMORY__STORE_BACKEND`). Preferences are injected into the agent system prompt (capped by `max_preferences_in_prompt`).

**State distillation** (`graph/distillation.py`).
Three-zone context compression for every LLM invocation (Hot = current turn verbatim, Warm = last `warm_turns` turns with truncated tool results, Cold = deterministic summary). The **checkpointer always stores the full unmodified history** — distillation only controls what the LLM *sees* per invocation. Target budget in `graph.state_distillation.max_context_tokens` (default 50k).

**Prompt caching** (Anthropic `cache_control`).
When `generation.prompt_caching_enabled=true` (default), the static prefix of the agent system prompt is annotated so Vertex AI / Anthropic reuses it across requests, saving ~90% of input-token cost on cache hits.

**Streaming**.
`POST /copilot` speaks the AG-UI protocol. The graph compiles with `output_schema=PublicState` so only a curated subset (`query`, `messages`, `errors`, `execution_meta`) reaches the frontend as `STATE_SNAPSHOT`. See [`docs/best-practices/copilotkit.md`](docs/best-practices/copilotkit.md) and [`docs/best-practices/ag-ui.md`](docs/best-practices/ag-ui.md).

**Skill plan trace + iteration** (spec 024).
Thinky-Actions skills with `mode: planner_renderer` ship a structured plan alongside the artifact. The tool wrapper (`tools/definitions/thinky/factory.py`) surfaces `plan_id` / `plan_summary` / `plan_url` on the success envelope, and the tool node forwards them as additive fields on `tool_output_metas` so the FE renders a plan-trace collapsible. Cross-session memory records the latest `plan_id` per `(thread_id, skill_id)`.

Iteration: when the agent detects an explicit reference to a prior plan (slide N, section X, "remove the testimonial") it sets `prior_plan_id` on the tool args, which routes the call to thinky-actions's `/api/v1/skills/edit` endpoint instead of `/api/v1/execute_lra`. The agent's `<skill_artifact_handling>` block is domain-agnostic — when the patcher refuses with `error.code == "low_confidence_patch"` and `error.details.suggestions` is non-empty, the agent renders the suggestion `label`s via `request_clarification` and dispatches the picked suggestion's `restated_request` on the next turn. Domain rules live in thinky-actions, not here. Iteration adoption is observable via the `retrieval_agent.skill_iteration_dispatched` span attribute on the tool span (SC-005, ≥ 30% target).

---

## Development Commands

```bash
uv sync                    # install dependencies

# Run
make agent-real            # start agent locally (real KB on :8000)
make docker-dev            # docker dev mode
make docker-prod           # docker prod mode (requires real KB)
make docker-down

# Test & lint
make test                  # unit tests
make test-int              # integration tests (requires KB)
make test-all
make lint                  # ruff + mypy

# Observability
make phoenix-up            # start Phoenix at http://localhost:6006
make phoenix-down
make phoenix-status

# Utilities (auto-resolve local port)
make health                # health check
make health-full           # health + LLM connectivity
make chat                  # interactive chat (generates traces)
make query                 # single REST query
make stream                # SSE stream
make golden-suite          # CI regression suite
make benchmark
make clean

# Evaluation (per-surface + Vertex AI)
make per-surface-eval            # full matrix (all surfaces × models × efforts)
make per-surface-eval-single SURFACE=agent_tool_decision
make per-surface-eval-fast       # quick smoke (1 model, low effort)
make per-surface-eval-matrix     # full matrix + Vertex AI scoring
make vertex-eval EVAL_RUN=latest
```

---

## Configuration

**Priority**: env vars > `.env` > YAML configs > Pydantic defaults. Use `__` as nested delimiter.

| Config area | YAML file | Key env vars |
|---|---|---|
| Agent core (retrieval, fusion, KB, proxy) | `configs/settings.yaml` | `KNOWLEDGE_BASE__*`, `RETRIEVAL__*`, `FUSION__*` |
| Infrastructure (checkpointer, rate limit, CORS, observability, memory, distillation, retries, instance metadata) | `configs/infra.yaml` | `CHECKPOINTER__BACKEND`, `OBSERVABILITY__*`, `RATE_LIMIT__*`, `GRAPH__CROSS_SESSION_MEMORY__*`, `GRAPH__STATE_DISTILLATION__*`, `INSTANCE_METADATA__*`, `METADATA_POOL__*`, `CORS__*` |
| LLM generation (all entry points + judge + prompt cache) | `configs/generation.yaml` | `GENERATION__MODEL`, `GENERATION__GATE_MODEL`, `GENERATION__AGENT_MODEL`, `GENERATION__DIRECT_RESPONSE_MODEL`, `GENERATION__JUDGE__MODEL`, `GENERATION__JUDGE__FALLBACK_MODEL`, `GENERATION__PROMPT_CACHING_ENABLED` |
| Tools (domain routing, web search, personal RAG) | `configs/tools.yaml` | `TOOLS__DOMAINS__<NAME>__BASE_URL`, `TAVILY_API_KEY`, `PERPLEXITY_API_KEY` |
| Evaluation (batch + online) | `configs/evaluation.yaml` | `ONLINE_EVAL__ENABLED`, `ONLINE_EVAL__SAMPLE_RATE`, `PIPELINE__MODEL`, `LLM_MODEL`, `EMBEDDING_MODEL_EVALUATION` |

**Graph tool knobs**: `RA_GRAPH_MAX_HOP_DEPTH` (default 5, min 1) caps graph traversal depth and is enforced inside the `graph_search` Cypher validator (applies to both variable-length `*m..n` bounds and fixed-hop chain length).

---

## Critical Gotchas

**AG-UI tools are request-driven.** Tools must be passed in the request body (AG-UI format). If the client sends zero tools the graph routes straight to `direct_response` — no retrieval happens. Discover tools via `GET /api/glass-box/tools`, then include them in the POST body.

**`user_context.user_id` is required for domain search.** The KB enforces `X-User-ID`. Omitting it causes domain tool failure with `"X-User-ID header required"`.

**`model_override` for A/B testing.** `agent_node` reads `config.configurable.model_override` for per-request model override (used in model comparison). `finalize_node` uses the same override when computing `config.model_id` and `config.settings_hash`.

**`span_id` must be captured before `graph.ainvoke()`.** LangGraph's instrumentor displaces the FastAPI root span from the OTEL async context during graph execution. `get_current_span_id()` returns `None` after `ainvoke()`. The sync endpoint captures it before; the copilot endpoint captures it inside `event_generator()` before the streaming loop starts.

**Evaluation runs must use an in-memory checkpointer.** `scripts/run_per_surface_eval.py` asserts `CHECKPOINTER__BACKEND=memory` to avoid leaking thousands of `eval-*` threads into a persistent Postgres. The `make per-surface-eval*` targets enforce this.

**Docker health check `start_period=120s`.** Both `Dockerfile` and `docker-compose.yml` set 120 s because Python module loading (~45 s) plus lifespan init (checkpointer, metadata pool, AKB metadata prefetch) reliably exceeds 60 s. Keep the two in sync — Compose fully overrides the image's `HEALTHCHECK`.

---

## Observability

Phoenix client API (use `client.spans`, not `client.annotations`):

```python
client = Client(base_url="http://localhost:6006")
client.spans.add_span_annotation(span_id=span_id, ...)
client.spans.get_span_annotations(span_ids=[span_id], project_identifier="...")
```

Notes:
- Auto-instrumented layers: LangChain/LangGraph (nodes, chains, tools), LiteLLM (tokens, costs), HTTPX (outbound AKB calls). ASGI lifecycle spans (`http send` / `http receive`) and HTTPX client spans are filtered out to keep traces clean.
- Root spans from FastAPI are `span_kind=UNKNOWN`. Set `required_span_kinds: []` in `evaluation.yaml`.
- `suppress_tracing()` must wrap both evaluator LLM calls **and** `ResultLogger.log_results_batch()` so eval spans never pollute the production Phoenix project.
- Latency and token totals are emitted as span attributes (`execution.total_latency_ms`, `execution.input_tokens`, etc.) and are filterable in the Phoenix UI.
- `prompt_hash` hashes the rendered system prompt content (not just the template).
- Golden-suite orchestration traces target `retrieval-agent-eval`; the LRA process writes to `retrieval-agent` (separate process, own OTEL config). Both sets carry a `ci:golden-suite` tag; set `OBSERVABILITY__PROJECT_NAME=retrieval-agent-eval` on the LRA process for full project-level isolation in CI.

Full guide: [`docs/best-practices/phoenix.md`](docs/best-practices/phoenix.md).

---

## Evaluation Pipeline

Two paths, both configured in `configs/evaluation.yaml`:

**Online eval** (per-query, fire-and-forget) — runs on both `/api/internal/query` and `/copilot`:
- Controlled by `online_eval.enabled` (override: `ONLINE_EVAL__ENABLED=true`).
- Factory instances cached across requests (`_cached_evaluator_factory` in `evaluation/online.py`).
- Evaluators/metrics resolved from `EvalSettings.metrics.phoenix` + `EvalSettings.metrics.ragas`.

**Batch / per-surface eval** (manual CLI):
- `scripts/run_batch_evaluation.py` — fetches Phoenix traces, runs evaluators, logs annotations back.
- `scripts/run_per_surface_eval.py` — runs each LLM surface (gate, agent tool decision, finalize self-report, judge grounding, analyze-and-plan) against golden fixtures and writes per-surface/consolidated/judge-narrative markdown reports.
- `scripts/run_vertex_eval.py` — Vertex AI PointwiseMetric scoring over surface results.
- `scripts/eval_full.py` — 7-step orchestrator (GCS fetch → silver → gold → Phoenix upload → experiment → reports) with an optional `--with-surfaces` hook.

**Annotations** (5 types): `hallucination`, `qa`, `relevance` (require retrieved contexts), `faithfulness` (requires contexts), `answer_relevancy` (question + answer only).

Full guide: [`docs/evaluation/pipeline-usage.md`](docs/evaluation/pipeline-usage.md).

---

## File Map

### Graph

```
src/retrieval_agent/graph/
├── retrieval_graph.py        # Graph assembly, routing, iteration budget
├── state.py                  # RetrievalState + PublicState TypedDicts, reducers
├── context.py                # AppContext (DI: kb_client, llm_generator)
├── checkpointer.py           # Memory / SQLite / Postgres backends
├── store.py                  # LangGraph Store (cross-session memory backend)
├── cross_session_memory.py   # Deterministic preference extraction + persist
├── distillation.py           # Three-zone sliding-window context compression
├── subgraphs/                # AG-UI wrapper + shared constants
└── nodes/
    ├── conversational_gate.py  # Cheap classifier (greetings vs substantive)
    ├── agent.py                # LLM + bind_tools; model_override support
    ├── tool_node.py            # Tool execution + result capping + AG-UI events
    ├── reflect.py              # Deterministic checkpoint (no LLM)
    ├── direct_response.py      # Zero-tool / conversational path
    ├── finalize.py             # ExecutionMeta + span attributes + judge dispatch
    └── judge.py                # Parallel adaptive judge (separate LLM call)
```

### Core

```
src/retrieval_agent/core/
├── config.py               # Pydantic settings (loads YAML + env)
├── types.py                # Result pattern (Success / Failure)
├── http_client.py          # Async KB API client (HTTP/2, retry, proxy auth)
├── instance_metadata.py    # AKB metadata cache (static + dynamic refresh)
├── messages.py             # Message helpers + <agent_metadata> tag utilities
├── attachments.py          # AttachmentRepresenter: PDF text extraction + image passthrough
├── correlation.py          # Correlation-id contextvars
├── logging.py              # Structlog configuration
└── debug_callback.py       # LangChain debug callback for /debug endpoint
```

### API

```
src/retrieval_agent/api/
├── router.py               # Main router (mounts /api/internal + /api/glass-box)
├── dependencies.py         # Singleton DI + lifecycle
├── helpers.py, models.py
├── metadata_pool.py        # Async Postgres pool for analytics
└── routes/
    ├── query.py            # POST /api/internal/query (+ /debug)
    ├── health.py           # /api/internal/health, /config
    ├── conversations.py    # List / stats / delete / rename + /api/glass-box/threads/*
    ├── export.py           # GET /api/internal/conversations/export (JSON / CSV)
    ├── analytics.py        # /api/internal/analytics
    ├── tools.py            # /api/glass-box/tools (+ /agui, /by-category/*, /{id})
    ├── feedback.py         # /api/glass-box/feedback
    └── copilot.py          # POST /copilot + /copilot/tools + /copilot/info (AG-UI SSE)
```

### Tools

```
src/retrieval_agent/tools/
├── registry/
│   ├── registry.py         # Tool registry
│   ├── loader.py           # YAML-driven discovery
│   └── models.py           # Tool metadata Pydantic models
└── definitions/
    ├── retrieval/          # domain_search (Weaviate + Neo4j + RRF)
    ├── sql/                # SQL retrieval (text-to-SQL via AKB)
    ├── graph/              # Neo4j Cypher generation
    ├── web_search/         # Tavily (search/deep/extract/crawl) + Perplexity (ask/search/reason/research)
    ├── personal/           # Personal RAG search
    └── utility/            # mermaid_chart, date_time, currency_converter, summarize, think, request_clarification, analyze_and_plan
```

### Generation

```
src/retrieval_agent/generation/
├── llm.py                  # LiteLLM + Instructor wrapper (+ prompt caching)
└── prompts.py              # System prompt templates (agent, gate, direct_response, judge)
```

### Observability

```
src/retrieval_agent/observability/
├── client.py               # TracerProvider + LangChain/LiteLLM/HTTPX instrumentors
├── config.py               # Observability settings (reads infra.yaml)
├── decorators.py           # @chain, @tool, @llm, with_trace_context(), suppress_tracing()
├── attributes.py           # add_node_attributes(), compute_hash()
├── spans.py                # Manual span helpers
├── span_annotations.py     # Typed span-annotation writers
├── metadata.py             # Trace metadata builders
├── scoring.py              # Phoenix annotation helpers (client.spans.* API)
├── retriever.py            # Retrieval-span emission helpers
└── url_utils.py            # URL sanitisation for span attributes
```

### Evaluation

```
src/retrieval_agent/evaluation/
├── config.py               # EvalSettings + OnlineEvalConfig
├── data_model.py           # EvaluationConfig, RAGSample, EvaluationResult
├── batch_runner.py         # Fetch-then-evaluate orchestrator
├── trace_fetcher.py        # Phoenix trace fetcher + filter
├── result_logger.py        # Phoenix annotation writer
├── online.py               # Online fire-and-forget per-query eval
├── context_utils.py        # Shared context extraction
├── retry.py                # with_retry() exponential backoff
├── workflow_state.py       # WorkflowManifest (content-hash caching for eval_full)
├── evaluators/             # Phoenix LLM-as-Judge: hallucination, qa, relevance
├── metrics/                # RAGAS: faithfulness, answer_relevancy, context_precision, context_recall
├── model_comparison.py     # Model A/B comparison
└── comparison_report.py    # Comparison report generation
```

### Scripts

```
scripts/
├── chat.py                     # Interactive chat
├── run_batch_evaluation.py     # Batch eval CLI
├── run_per_surface_eval.py     # Per-surface eval (5 LLM surfaces × models × efforts)
├── run_vertex_eval.py          # Vertex AI PointwiseMetric scoring
├── eval_full.py                # Full eval orchestrator (7-step + optional --with-surfaces)
├── golden_query_suite.py       # CI regression suite
├── generate_synthetic_dataset.py
├── curate_dataset_llm.py
├── upload_dataset_to_phoenix.py
├── run_model_comparison.py
├── run_agentic_acceptance.py
├── check_llm.py
└── benchmark.py
```

### Configuration

```
configs/
├── settings.yaml           # Retrieval + fusion + KB connection
├── infra.yaml              # Checkpointer, rate limit, CORS, observability, retries, metadata pool, memory, distillation, instance metadata
├── generation.yaml         # LLM entry points (gate, agent, direct_response, judge)
├── evaluation.yaml         # Eval pipeline + online eval + acceptance gates
└── tools.yaml              # Tool registry + domain configs
src/retrieval_agent/server.py   # FastAPI app factory
src/retrieval_agent/main.py     # CLI entry point
```

---

## API Reference

### Query (REST, non-streaming)

```
POST /api/internal/query
Body:
  query: str                                      # required
  conversation_id: str | None
  user_context:
    user_id: str                                  # required for domain search
    department: str
    role: str
    template_id: str                              # prompt template UUID (analytics)
    template_prompt: str                          # persona → <user_persona> block
  tools: [{name, description, parameters}]        # AG-UI format; required for retrieval

Response headers: X-Trace-ID: <phoenix-span-id>
Response:
  answer: str
  sources: list[str]
  tokens_used: int
  latency_ms: float
  retrieval_counts: {weaviate, neo4j, fused}
  errors: list[str]

POST /api/internal/query/debug      # same shape + per-node trace for dashboards
```

### Health & config

```
GET /api/internal/health
→ {status, kb_connection, llm_connection, version, checkpointer_backend, data_sources}

GET /api/internal/config            # non-sensitive runtime config snapshot
```

### Conversations (internal)

```
GET    /api/internal/conversations                     # list (paginated, date-filterable, user_id scoped)
GET    /api/internal/conversations/{thread_id}/stats   # per-conversation stats
DELETE /api/internal/conversations/{thread_id}
PATCH  /api/internal/conversations/{thread_id}         # update title
GET    /api/internal/conversations/export              # JSON or CSV bulk download (streaming)
GET    /api/internal/analytics                         # dashboard aggregates (Postgres-backed)
```

### Glass Box (frontend-facing, proxied by GBBE)

```
GET /api/glass-box/tools                          # available tools list
GET /api/glass-box/tools/agui                     # tools in AG-UI schema
GET /api/glass-box/tools/by-category/{category}
GET /api/glass-box/tools/{tool_id}
GET /api/glass-box/threads/{thread_id}/state      # thread state (LangGraph format)
GET /api/glass-box/threads/{thread_id}/messages   # paginated message history
POST /api/glass-box/feedback                      # per-message feedback
```

### AG-UI / CopilotKit

```
POST /copilot                                     # AG-UI SSE stream
GET  /copilot/tools                               # tools in AG-UI format
GET  /copilot/health
GET  /copilot/info                                # agent discovery for CopilotKit Runtime
```

---

## Documentation Index

| Topic | File |
|---|---|
| Architecture deep dive | [`docs/architecture/overview.md`](docs/architecture/overview.md) |
| Quick start & setup | [`docs/getting-started/quickstart.md`](docs/getting-started/quickstart.md) |
| Local Docker setup (multi-repo) | [`docs/getting-started/local-docker-setup.md`](docs/getting-started/local-docker-setup.md) |
| LangGraph patterns | [`docs/best-practices/langgraph.md`](docs/best-practices/langgraph.md) |
| Phoenix observability | [`docs/best-practices/phoenix.md`](docs/best-practices/phoenix.md) |
| AG-UI / CopilotKit | [`docs/best-practices/copilotkit.md`](docs/best-practices/copilotkit.md) |
| AG-UI protocol events | [`docs/best-practices/ag-ui.md`](docs/best-practices/ag-ui.md) |
| Evaluation pipeline | [`docs/evaluation/pipeline-usage.md`](docs/evaluation/pipeline-usage.md) |
| Evaluation logic | [`docs/evaluation/evaluation-logic.md`](docs/evaluation/evaluation-logic.md) |
| Instance metadata design | [`docs/architecture/instance-metadata.md`](docs/architecture/instance-metadata.md) |
| Observability + eval guide | [`docs/observability/evaluation-guide.md`](docs/observability/evaluation-guide.md) |
| Observability platform diagrams | [`docs/observability/platform-diagrams.md`](docs/observability/platform-diagrams.md) |
| Conversational intent analytics | [`docs/observability/conversational-intent.md`](docs/observability/conversational-intent.md) |
| Analytics dashboard contract | [`docs/observability/dashboard-contract.md`](docs/observability/dashboard-contract.md) |
| Platform architecture (top-level) | [`docs/architecture/top-level-ignition.md`](docs/architecture/top-level-ignition.md) |
| Platform architecture (deep) | [`docs/architecture/deep-ignition.md`](docs/architecture/deep-ignition.md) |
| Cross-repo topology | [`docs/architecture/repo-topology.md`](docs/architecture/repo-topology.md) |
| Spec Kit setup | [`docs/getting-started/speckit-setup.md`](docs/getting-started/speckit-setup.md) |

## Active Technologies
- Python 3.13 (thinky-actions), inlined HTML/CSS/JavaScript (no transpile) + Pydantic v2 (plan models), Jinja2 (templates), MarkupSafe (renderer), bleach (freeform sanitisation), `html2canvas`/`jsPDF` from CDN (PDF export, lazy-loaded at click) (026-html-output-fidelity)
- GCS sidecar `plan.json` (durable, unchanged); LangGraph cross-session store (hot, unchanged). Renderer reads `assets/*.css` and `assets/*.js` at render time from the bundled skill directory. (026-html-output-fidelity)

## Recent Changes
- 026-html-output-fidelity: Added Python 3.13 (thinky-actions), inlined HTML/CSS/JavaScript (no transpile) + Pydantic v2 (plan models), Jinja2 (templates), MarkupSafe (renderer), bleach (freeform sanitisation), `html2canvas`/`jsPDF` from CDN (PDF export, lazy-loaded at click)
