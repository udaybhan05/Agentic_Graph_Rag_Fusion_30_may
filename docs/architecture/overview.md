# Retrieval Agent Architecture

Lean ReAct with a conversational gate at the entry and a parallel adaptive judge at the exit.

## High-level system overview

```mermaid
flowchart TB
    Client[Client / CopilotKit · CLI · REST]
    Client -->|SSE / HTTP| FastAPI

    subgraph FastAPI[FastAPI server]
        direction TB
        E1["/copilot — AG-UI agent SSE"]
        E2["/api/internal/query — REST"]
        E3["/api/internal/health — liveness"]
        E4["/api/glass-box/* — frontend"]
        E5["/api/internal/conversations/* — history + export"]
    end

    FastAPI -->|AppContext DI| Graph

    subgraph Graph[LangGraph StateGraph]
        direction TB
        Flow[Gate path / gate → agent ↔ tools/reflect → finalize]
        Flow2[Direct path / gate → direct_response → finalize]
        CP[Checkpointer / memory · sqlite · postgres]
        STORE[LangGraph Store / cross-session prefs]
    end

    Graph --> Tools[Tool execution]
    Graph --> LLM[LLM entry points / gate · agent · direct · judge]

    Tools --> Proxy[Thinky-Proxy / HTTP/2]
    Tools --> Web[Web search / Tavily · Perplexity]
    Tools --> MiniRAG[Personal-mini-RAG]
    Proxy --> KB[AKB / Weaviate + Neo4j]

    subgraph Startup[Startup lifespan]
        META[Instance Metadata Store / static + dynamic 15 min]
    end

    FastAPI -.->|init| META
    META -.->|fetch| Proxy

    style Client fill:#ecfdf5,stroke:#059669,color:#064e3b
    style FastAPI fill:#eff6ff,stroke:#2563eb,color:#1e3a5f
    style Graph fill:#faf5ff,stroke:#7c3aed,color:#4c1d95
    style META fill:#fef3c7,stroke:#d97706,color:#78350f
```

## Query processing flows

Three execution paths, chosen at entry by `route_entry` in `graph/retrieval_graph.py`:

| Flow | Condition | Path |
|---|---|---|
| **A** — substantive query with tools (common) | `tools present` + gate says `substantive` | `gate → agent ↔ (tools → reflect)* → finalize` |
| **B** — greeting / acknowledgement | `tools present` + gate says `conversational` | `gate → direct_response → finalize` |
| **C** — caller opted out | `tools array empty` | `direct_response → finalize` |

### Flow A — substantive query with tools

```mermaid
flowchart TB
    Q["User: How does Uber evaluate new features?"]
    Q --> ENTRY{tools in request?}
    ENTRY -->|yes| GATE["1. Conversational gate / Structured classifier · ~200 in / ~20 out"]
    GATE -->|substantive| AGENT1["2. Agent / Decides: domain KB + web search"]
    AGENT1 -->|tool_calls| TOOLS1["3. Tools / Parallel execution · two-phase capping"]
    TOOLS1 --> REFLECT1["4. Reflect (deterministic) / Round 1/3 · summary checkpoint"]
    REFLECT1 --> AGENT2["5. Agent / Reads checkpoint · calls mermaid_chart"]
    AGENT2 -->|tool_calls| TOOLS2["6. Tools"]
    TOOLS2 --> REFLECT2["7. Reflect (Round 2/3)"]
    REFLECT2 --> AGENT3["8. Agent / Sufficient data → final answer"]
    AGENT3 -->|text only| FINALIZE["9. Finalize / ExecutionMeta + span attrs / (dispatches judge in parallel)"]
    FINALIZE -.parallel.-> JUDGE["Parallel judge / Typed JudgeVerdict / (confidence · grounding · reasoning)"]
    JUDGE -.verdict.-> FINALIZE
    FINALIZE --> RESP((Response))

    style GATE fill:#0f766e,color:#fff,stroke:#134e4a
    style AGENT1 fill:#1e40af,color:#fff,stroke:#1e3a8a
    style AGENT2 fill:#1e40af,color:#fff,stroke:#1e3a8a
    style AGENT3 fill:#1e40af,color:#fff,stroke:#1e3a8a
    style TOOLS1 fill:#b45309,color:#fff,stroke:#92400e
    style TOOLS2 fill:#b45309,color:#fff,stroke:#92400e
    style REFLECT1 fill:#6d28d9,color:#fff,stroke:#5b21b6
    style REFLECT2 fill:#6d28d9,color:#fff,stroke:#5b21b6
    style JUDGE fill:#374151,color:#fff,stroke:#1f2937,stroke-dasharray:4 3
```

### Flow B — greeting / acknowledgement (gate short-circuit)

```mermaid
flowchart LR
    Q["User: Hi / Thanks"] --> GATE["Gate / classifies as greeting / ack"]
    GATE -->|direct_response| DR["Direct response / Plain LLM completion"]
    DR --> FINALIZE["Finalize / (judge skipped — no tool rounds)"]
    FINALIZE --> RESP((Response))

    style GATE fill:#0f766e,color:#fff,stroke:#134e4a
    style DR fill:#047857,color:#fff,stroke:#065f46
```

The gate keeps the large agent system prompt and tool schemas off the wire for pure conversational turns.

### Flow C — caller opted out of retrieval

```mermaid
flowchart LR
    Q["Query (tools array empty)"] --> DR["Direct response / No gate; caller already decided"]
    DR --> FINALIZE
    FINALIZE --> RESP((Response))

    style DR fill:#047857,color:#fff,stroke:#065f46
```

## Node details

Seven nodes total — six on-path plus the off-path judge.

| # | Node | LLM? | Role |
|---|---|---|---|
| 1 | `conversational_gate` | yes (cheap) | Structured classifier; routes greetings to `direct_response`, everything else to `agent` |
| 2 | `agent` | yes (primary) | LLM with bound tools; emits tool_calls or final text |
| 3 | `tools` | no | Parallel tool execution + two-phase capping + AG-UI events |
| 4 | `reflect` | no | Deterministic checkpoint between rounds (iteration guard + summary) |
| 5 | `direct_response` | yes | Plain completion when no tools are in play |
| 6 | `finalize` | no | ExecutionMeta + span attrs; dispatches the judge |
| 7 | `judge` (off-path) | yes | Parallel adaptive scorer; primary source for confidence/grounding |

### 1. Conversational gate (`conversational_gate_node`)

Cheap structured LLM call that classifies the turn as `substantive` or `conversational` and routes via `Command(goto=...)`. Runs on ~200 input tokens with a minimal system prompt — the full agent prompt and tool schemas are not loaded for conversational turns.

- Sees only the last human message and a tiny history slice
- Returns a `ConversationalGateResult` (Pydantic) — no free-form output
- Independent model (`generation.gate_model`) that falls back to `generation.model`

**Spec 020 extension**: when `graph.turn_intent.flag_state != "disabled"`, the same call also emits a tool-lane classification (`LLM_ONLY | INTERNAL | HYBRID | EXTERNAL | UNDETERMINED`) with confidence, reasoning, and two evidence lists. Live AKB vocabulary from `instance_metadata` is injected as context — not as a keyword list — so the classifier decides semantically. The result lands on `state.turn_intent` and drives both the `<turn_intent>` block injected into the agent prompt (in `guided`/`enforced` states) and the lane-alignment verifier at `tool_node`. See `specs/020-tool-lane-selection/` for the full design and rollout runbook.

### 2. Agent (`agent_node`)

LLM with bound tools (`model.bind_tools(tools)`). Decides whether to call more tools or emit final text.

- Reads `state["tools"]` from the AG-UI request and binds them
- System prompt is built dynamically from tool guides (`tools.yaml`) plus any `user_context.template_prompt` injected as a `<user_persona>` block, plus cross-session preferences fetched from the LangGraph Store
- State distillation runs immediately before every LLM call to keep the message list inside `graph.state_distillation.max_context_tokens`
- Anthropic `cache_control` is applied to the static prefix when `generation.prompt_caching_enabled=true`
- Supports `reasoning_effort` for thinking-capable models (Gemini 2.5, Claude 4 series)
- Honors `config.configurable.model_override` for per-request A/B (used by model comparison runs)
- Returns an `AIMessage` with either `tool_calls` (loop) or plain text (go to `finalize`)

### 3. Tool node (`tool_node_fn`)

Wraps LangGraph's native `ToolNode`.

- Sets request-scoped `ContextVar`s (user_id, document filters) before execution
- Parallel tool execution within a round (capped by `graph.max_parallel_tool_calls`, default 25)
- Two-phase result capping per tool (see `tools.yaml`): per-chunk cap + overall safety net
- Emits AG-UI `TOOL_CALL_*` events for consumer display

### 4. Reflect (`reflect_node`) — deterministic

Structured checkpoint between tool rounds. **No LLM call.**

- Counts productive rounds (excluding zero-cost tools like `analyze_and_plan`)
- Builds a compact tool-result summary
- Injects a `SystemMessage` checkpoint into message history (`rounds used · remaining · what was received`)
- Tripled as a budget guard: routing reads the iteration count to force a final answer once `graph.max_tool_iterations` is hit

The previous reflect implementation made an additional LLM call; that was removed in the lean architecture because the agent's self-review inside `agent_node` covers the same signal at no extra cost.

### 5. Direct response (`direct_response_node`)

Plain LLM completion for greetings, acknowledgements, and the tool-less path.

- No tool binding, no reflect loop
- Separate entry point (`generation.direct_response_model`) so operators can pick a cheaper model than the agent

### 6. Finalize (`finalize_node`)

Deterministic observability-metadata node plus the dispatcher for the parallel judge.

- Scans the message stream to compute: tool rounds, token usage, tool categories, intent, latency
- Writes filterable Phoenix span attributes (`execution.total_latency_ms`, `execution.input_tokens`, `agent.tool_rounds`, etc.) on the finalize span (pinned at entry with `capture_current_span` because the judge await may outlive OpenInference's node-span boundary)
- Dispatches the judge task via `asyncio.gather`
- Reconciles three confidence sources in priority order (see the flow below)

```mermaid
flowchart LR
    FIN[Finalize enters] --> DISP[Dispatch judge task]
    DISP --> META[Parse &lt;agent_metadata&gt; tag]
    DISP --> DET["Compute deterministic / fallback verdict"]
    DISP --> WAIT["await judge / (bounded by timeout_ms)"]

    WAIT -->|verdict| R{Reconcile}
    DET --> R
    META --> R

    R -->|1. judge ok| OUT["ExecutionMeta / source = judge"]
    R -->|2. judge skipped/timeout + tag present| OUT2["ExecutionMeta / source = agent_metadata"]
    R -->|3. everything else| OUT3["ExecutionMeta / source = deterministic_fallback"]

    style WAIT fill:#374151,color:#fff,stroke:#1f2937,stroke-dasharray:4 3
    style OUT fill:#059669,color:#fff,stroke:#065f46
    style OUT2 fill:#0891b2,color:#fff,stroke:#0e7490
    style OUT3 fill:#ca8a04,color:#fff,stroke:#854d0e
```

The `<agent_metadata>` tag is stripped from user-facing output by the streaming path (`AgentMetadataStripper`) and by `strip_agent_metadata_text` on the REST response.

### 7. Judge (`judge_node`) — off-path

Separate LLM call running concurrently with `finalize`. Produces a typed `JudgeVerdict`.

- **Adaptive** — a real LLM scores the answer against the actual tool trace; not a heuristic
- **Type-safe** — Instructor + LiteLLM populate `JudgeVerdict(confidence, grounding, reasoning)` with validated enums
- **Bounded** — total user-perceived latency is capped by `judge.timeout_ms`; on timeout or error, finalize falls back to the deterministic value and the request never fails on judge failure
- **Isolated provider** — defaults to a different provider from the main agent so a provider outage doesn't kill scoring (e.g. Vertex AI Gemini judge when agent is Anthropic Claude)
- **Overflow re-fit** — if the rendered prompt exceeds `judge.max_prompt_chars`, `max_chars_per_tool_result` is halved iteratively (down to `overflow_min_chars_per_tool_result`) until it fits; if it still doesn't, the call retries against `fallback_model` (a cheaper 1M-context model) before giving up
- **Simple-turn downgrade** — on single-round, high-signal turns (one tool, `max_relevance_score >= simple_turn_relevance_floor`), the judge is automatically routed through `fallback_model`, saving ~60% of per-turn judge token spend without changing the verdict

```mermaid
flowchart TB
    ENTER[judge_node enters] --> GATE{simple turn?}
    GATE -->|yes| FB1["Use fallback_model (cheaper)"]
    GATE -->|no| PRIMARY["Primary judge_model"]
    PRIMARY --> RENDER[Render prompt]
    RENDER --> CHECK{within max_prompt_chars?}
    CHECK -->|yes| CALL[LiteLLM call]
    CHECK -->|no| SHRINK[halve max_chars_per_tool_result]
    SHRINK --> RENDER
    CHECK -->|still overflow| FB2["Retry against fallback_model"]
    FB1 --> CALL
    FB2 --> CALL
    CALL --> V[JudgeVerdict]

    style FB1 fill:#0891b2,color:#fff,stroke:#0e7490
    style FB2 fill:#0891b2,color:#fff,stroke:#0e7490
    style CALL fill:#1e40af,color:#fff,stroke:#1e3a8a
```

What the judge sees:
- User's last human turn (full text)
- Final answer (flattened, metadata-stripped)
- A structured summary of every tool call: `{name, status, result_chars, content_preview}` with preview length capped by `max_chars_per_tool_result` (default 4 000) and up to `max_tool_results` calls (default 8)

What it does **not** see: the full system prompt, conversation history, or intermediate thinking blocks.

## Cross-cutting capabilities

### Cross-session user memory

`graph/cross_session_memory.py` + `graph/store.py`. Persists explicit user preferences across conversations using LangGraph Store.

```mermaid
flowchart LR
    MSG[User message] --> EXT["Deterministic extractor / regex-driven · no LLM"]
    EXT -->|currency · format · forget-my-X| STORE[("LangGraph Store / Memory / Postgres")]
    STORE --> INJ["Inject as / &lt;user_preferences&gt; block"]
    INJ --> AGENT[Agent system prompt]

    style EXT fill:#0f766e,color:#fff,stroke:#134e4a
    style STORE fill:#1e40af,color:#fff,stroke:#1e3a8a
    style INJ fill:#6d28d9,color:#fff,stroke:#5b21b6
```

- Extraction is **deterministic** (not an LLM call) — patterns for currency, response format, explicit forget-intents, etc.
- Backend follows `checkpointer.backend` by default; override with `GRAPH__CROSS_SESSION_MEMORY__STORE_BACKEND`.
- Injected preference lines are capped by `max_preferences_in_prompt` (default 10) to prevent prompt bloat.
- Disable per-deployment with `graph.cross_session_memory.enabled=false`.

### State distillation (context compression)

`graph/distillation.py`. Three-zone sliding window applied before every LLM invocation.

```mermaid
flowchart LR
    subgraph CP["Checkpointer"]
        FULL[("Full history / (never modified)")]
    end

    FULL --> D{Distill per LLM call}
    D --> H["Hot / current turn / verbatim"]
    D --> W["Warm / last N turns / tool results truncated"]
    D --> C["Cold / older turns / deterministic digest"]
    H --> LLM((LLM call))
    W --> LLM
    C --> LLM

    style FULL fill:#1e40af,color:#fff,stroke:#1e3a8a
    style H fill:#dc2626,color:#fff,stroke:#991b1b
    style W fill:#f59e0b,color:#fff,stroke:#b45309
    style C fill:#6b7280,color:#fff,stroke:#374151
```

| Zone | Contents | Compression |
|---|---|---|
| **Hot** | Current turn (last `HumanMessage` through head) | None — verbatim |
| **Warm** | Previous `warm_turns` turns (default 2) | Tool results truncated to `warm_tool_result_chars` (default 500) |
| **Cold** | Everything older | Replaced with a deterministic conversation digest capped at `cold_summary_max_chars` (default 2 000) |

Target total: `graph.state_distillation.max_context_tokens` (default 50 000).

**Critical**: the checkpointer always stores the **full unmodified history**. Distillation only controls what each LLM invocation *sees*. When `include_distillation_notice=true`, a short system message tells the LLM the history was compressed so it doesn't hallucinate missing turns.

### Prompt caching

When `generation.prompt_caching_enabled=true` (default), `llm.py` annotates the static prefix of the agent system prompt with Anthropic `cache_control`. Vertex AI / Anthropic reuse the cached prefix across requests, saving ~90% of input-token cost on cache hits. Only the suffix (dynamic user message, tool outputs) counts as fresh tokens.

```mermaid
flowchart LR
    SP[System prompt] --> STATIC["Static prefix / (~5 000 tokens · cached)"]
    SP --> DYN["Dynamic suffix / user message · tool outputs"]
    STATIC -.cache hit.-> PROV["Provider (Vertex / Anthropic)"]
    DYN --> PROV
    PROV --> RESP[Response]

    style STATIC fill:#059669,color:#fff,stroke:#065f46
    style DYN fill:#dc2626,color:#fff,stroke:#991b1b
```

## State schema

```mermaid
classDiagram
    class RetrievalState {
        +query: str
        +messages: list~BaseMessage~ «add_messages reducer»
        +errors: list~str~ «accumulate_errors reducer»
        +user_context: UserContext
        +tools: list~dict~ «AG-UI tools array»
        +ag_ui: dict «AG-UI namespace»
        +documents: list~dict~ «uploaded docs for multimodal»
        +gate_classification: str «substantive / conversational»
        +tool_rounds: int
        +execution_meta: ExecutionMeta
    }

    class UserContext {
        +user_id: str
        +department: str
        +role: str
        +template_id: str
        +template_prompt: str
    }

    class PublicState {
        +query
        +messages
        +errors
        +execution_meta
    }

    RetrievalState --> UserContext
    RetrievalState --> PublicState : output_schema (AG-UI filter)
```

The graph compiles with `output_schema=PublicState` so AG-UI `STATE_SNAPSHOT` events carry only the curated subset — internal signals stay in `RetrievalState` for the server but never leak to the frontend.

## Tool system

### Tool registry

All tools are declared in `configs/tools.yaml` and loaded via `tools/registry/`.

| Category | Examples | Description |
|---|---|---|
| Domain retrieval | `emagine`, `legal`, `bids`, ... | Per-AKB retrieval (Weaviate + Neo4j → RRF) |
| SQL | `sql_retrieval` | Text-to-SQL via AKB |
| Graph | `graph_search` | Text-to-Cypher for Neo4j |
| Web search | `tavily_search`, `tavily_deep`, `tavily_extract`, `tavily_crawl`, `perplexity_ask`, `perplexity_search`, `perplexity_reason`, `perplexity_research` | Tavily + Perplexity variants |
| Personal | `personal_rag` | User-uploaded documents via personal-mini-rag |
| Utility | `mermaid_chart`, `date_time`, `currency_converter`, `summarize`, `think`, `request_clarification`, `suggest_followups`, `analyze_and_plan` | Zero-cost and LLM-local tools |

Zero-cost tools (`graph.zero_cost_tools`) do not consume the iteration budget — a round that only calls `analyze_and_plan` or the terminal `suggest_followups` is free. `suggest_followups` is a terminal tool: the graph routes `tools → finalize` (skipping `reflect`) when it is the only tool in the batch.

### Domain retrieval with RRF

```mermaid
flowchart LR
    Q[Query] --> P[Parallel execution]
    P --> W["Weaviate / hybrid · limit=10"]
    P --> N["Neo4j / fulltext · limit=10"]
    W --> RRF["RRF fusion / dedup + re-rank"]
    N --> RRF
    RRF --> TOP["Top-k / normalized scores"]

    style RRF fill:#c2410c,color:#fff,stroke:#9a3412
```

RRF: `score(doc) = Σ 1 / (k + rank_in_source)` with `k = 60` (literature standard).

### Tool result capping

Two-phase truncation, configured per tool:

1. **Per-chunk** (`max_chars_per_chunk`) — caps each individual result
2. **Overall** (`max_result_chars`) — safety net on total `ToolMessage` content

Capping is applied inside the tool node so the agent never sees raw oversized payloads.

## Routing logic

```mermaid
flowchart TB
    START --> ROUTE{tools present?}
    ROUTE -->|no| DIRECT[direct_response]
    ROUTE -->|yes| GATE[conversational_gate]

    GATE -->|substantive| AGENT
    GATE -->|conversational| DIRECT

    AGENT --> DECIDE{agent response?}
    DECIDE -->|has tool_calls| BUDGET{rounds &lt; max?}
    DECIDE -->|text only| FINALIZE

    BUDGET -->|yes| TOOLS
    BUDGET -->|no| FINALIZE

    TOOLS --> REFLECT
    REFLECT --> AGENT

    DIRECT --> FINALIZE
    FINALIZE -.parallel.-> JUDGE
    JUDGE -.verdict.-> FINALIZE
    FINALIZE --> END_NODE

    style GATE fill:#0f766e,color:#fff,stroke:#134e4a
    style AGENT fill:#1e40af,color:#fff,stroke:#1e3a8a
    style TOOLS fill:#b45309,color:#fff,stroke:#92400e
    style REFLECT fill:#6d28d9,color:#fff,stroke:#5b21b6
    style DIRECT fill:#047857,color:#fff,stroke:#065f46
    style JUDGE fill:#374151,color:#fff,stroke:#1f2937,stroke-dasharray:4 3
```

`route_entry` skips the gate entirely when the caller provides zero tools — the gate only adds value when a decision to use tools is still open.

**Iteration budget scoping.** The budget counter is per-turn: routing finds the last real `HumanMessage` (skipping reflect's injected checkpoints) and counts rounds from there. A follow-up question in the same thread is not blocked by the previous turn's round count. Zero-cost tools (`graph.zero_cost_tools`) don't count against the budget — a round that only calls `analyze_and_plan` is free.

## API layer

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/copilot` | AG-UI agent endpoint (SSE) |
| `GET` | `/copilot/tools` | Tools in AG-UI format |
| `GET` | `/copilot/health` | CopilotKit health check |
| `GET` | `/copilot/info` | Agent discovery |
| `POST` | `/api/internal/query` | REST query |
| `POST` | `/api/internal/query/debug` | Debug trace (development) |
| `GET` | `/api/internal/health` | Liveness / readiness |
| `GET` | `/api/internal/config` | Current effective config |
| `GET` | `/api/internal/analytics` | Analytics dashboard data |
| `GET` / `PATCH` / `DELETE` | `/api/internal/conversations[/{id}]` | List / rename / delete conversations |
| `GET` | `/api/internal/conversations/{id}/stats` | Per-conversation stats |
| `GET` | `/api/internal/conversations/export` | Bulk export (JSON or CSV, streaming) |
| `GET` | `/api/glass-box/tools` | Tool listing for frontend |
| `GET` | `/api/glass-box/tools/agui` | Tools in AG-UI schema |
| `GET` | `/api/glass-box/tools/by-category/{category}` | Filter by category |
| `GET` | `/api/glass-box/threads/{id}/state` | Thread state (LangGraph format) |
| `GET` | `/api/glass-box/threads/{id}/messages` | Paginated message history |
| `POST` | `/api/glass-box/feedback` | Per-message feedback |

Response header `X-Trace-ID` carries the Phoenix span ID for trace correlation (for example, from model-comparison runs).

## Checkpointing (conversation memory)

```mermaid
sequenceDiagram
    participant U as User
    participant G as Graph
    participant C as Checkpointer

    Note over U,C: Turn 1
    U->>G: Query (thread_id = conv-abc123)
    G->>G: gate → agent → (tools → reflect → agent)* → finalize
    G->>C: Save messages (FULL history, no distillation)

    Note over U,C: Turn 2
    U->>G: Follow-up (same thread_id)
    G->>C: Load previous messages
    C-->>G: [Human, AI, Tool, AI, ...]
    G->>G: Distill into Hot/Warm/Cold zones (per LLM call)
    G->>G: Agent sees compressed view; checkpoint keeps full history
    G->>C: Save updated messages
```

| Backend | Persistence | Multi-instance | Use case |
|---|---|---|---|
| `memory` | No | No | Development, evaluation runs |
| `sqlite` | Yes | No | Single-instance deployment |
| `postgres` | Yes | Yes | Production |

The LangGraph Store (cross-session memory) follows the same backend by default but can be overridden via `GRAPH__CROSS_SESSION_MEMORY__STORE_BACKEND`.

## Instance metadata store

Caches metadata from AKB instances in-memory so tools can access categories, KG ontology, and relational schemas without per-request HTTP calls. Full design: [INSTANCE_METADATA_DESIGN.md](instance-metadata.md).

```mermaid
sequenceDiagram
    participant S as Server lifespan
    participant Store as InstanceMetadataStore
    participant P as Thinky-Proxy
    participant AKB as Agentic KB

    Note over S,AKB: Startup (once)
    S->>Store: initialize(base_urls)
    Store->>P: GET /api/v1/documents/categories
    P->>AKB: (X-DeepBE-Secret)
    AKB-->>P: {categories: [...]}
    P-->>Store: response
    Store->>P: GET /api/v1/schema/static
    P-->>Store: {graph, relational, vector}
    Store->>P: GET /api/v1/schema/dynamic
    P-->>Store: {graph, vector}
    Store-->>S: ready

    Note over Store,AKB: Background (every 15 min)
    loop Dynamic refresh
        Store->>P: GET /api/v1/schema/dynamic
        P-->>Store: {graph, vector}
    end
```

| Layer | Contents | Refresh |
|---|---|---|
| Static | Categories, KG ontology (YAML), relational schemas (TOON) | Once at startup |
| Dynamic | Live Neo4j metadata (labels, relationships, constraints) | Every 15 min |

```python
from retrieval_agent.core.instance_metadata import get_metadata_store

store = get_metadata_store()
categories      = store.get_categories("http://akb:8000")
graph_schema    = store.get_static_graph("http://akb:8000")
dynamic_graph   = store.get_dynamic_graph("http://akb:8000")
```

Configuration (`configs/infra.yaml`):

```yaml
instance_metadata:
  enabled: true
  dynamic_refresh_interval_seconds: 900
  fetch_timeout_seconds: 15.0
  fail_on_init_error: false   # true for production
```

## Configuration hierarchy

```mermaid
flowchart TB
    ENV["1. Process env vars / e.g. GENERATION__MODEL=gpt-4o / (\_\_ nested delimiter)"]
    ENV --> DOTENV["2. .env file / loaded via dotenv / (also \_\_ nested delimiter)"]
    DOTENV --> YAML["3. configs/*.yaml / settings · infra · generation · tools · evaluation / (sorted alphabetically, later wins on overlap)"]
    YAML --> PYDANTIC["4. Pydantic defaults"]

    style ENV fill:#fee2e2,stroke:#dc2626,color:#7f1d1d
    style DOTENV fill:#fef3c7,stroke:#d97706,color:#78350f
    style YAML fill:#fef9c3,stroke:#ca8a04,color:#713f12
    style PYDANTIC fill:#dbeafe,stroke:#2563eb,color:#1e3a5f
```

Third-party SDK variables (`GOOGLE_CLOUD_PROJECT`, `TAVILY_API_KEY`, etc.) are kept with flat names in `.env` and read directly by external libraries from `os.environ`.

## Performance characteristics

| Component | Cost | Parallelism |
|---|---|---|
| Conversational gate | 1 structured LLM call (~200 in / ~20 out) | Sequential |
| Agent | 1 LLM call per round (~4–12 s @ Sonnet 4.6, medium effort) | Sequential (decision gate) |
| Tool execution | HTTP / LLM calls | Parallel within round (cap: `max_parallel_tool_calls`) |
| Reflect | Pure Python | Negligible |
| Direct response | 1 LLM call (~2–5 s @ Haiku 4.5) | Sequential |
| Finalize | Deterministic Python | Negligible |
| Judge | 1 LLM call (~2–5 s, separate provider) | Parallel with finalize (bounded by `judge.timeout_ms`) |
| RRF fusion | CPU-bound | Negligible |
| State distillation | Deterministic Python | Negligible (runs before every LLM call) |
| Cross-session memory | Deterministic regex + Store read/write | Negligible |
| Prompt caching | Cache hit: ~10× input-token cost reduction on the static prefix | Provider-side |

Gate + judge together add at most one cheap LLM call each to the critical path. The judge runs concurrently with finalize, so it rarely contributes to user-perceived latency when the deterministic fallback is also computed. On cache hits, agent input-token cost is dominated by the dynamic user-turn suffix rather than the (much larger) system prompt.
