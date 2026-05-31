# Phoenix Best Practices

> Open-source LLM observability for the Retrieval Agent using Arize Phoenix.

## Overview

Phoenix provides tracing, evaluation, and analytics for LLM applications. It's significantly simpler to self-host than alternatives, requiring only a single container with no external databases.

**Key Advantages:**
- **Single Container**: No PostgreSQL, ClickHouse, Redis, or S3 required
- **Auto-instrumentation**: LangChain/LangGraph traced automatically via OpenInference
- **OTEL-native**: Standard OpenTelemetry integration
- **No API Keys**: Self-hosted version needs no authentication setup
- **Rich Decorators**: `@chain`, `@tool`, `@llm`, `@agent` for custom functions
- **Privacy Controls**: TraceConfig for hiding sensitive data

---

## Quick Start

### 1. Start Phoenix Server

```bash
make phoenix-up
```

### 2. Set Environment

```bash
export OBSERVABILITY__ENDPOINT="http://localhost:6006/v1/traces"
export OBSERVABILITY__PROJECT_NAME="retrieval-agent"
```

### 3. Start Agent & Query

```bash
make agent-real
make query
```

### 4. View Traces

Open http://localhost:6006 in your browser.

---

## Architecture

```mermaid
flowchart TB
    subgraph App["Application"]
        direction TB
        S1["startup: register_tracing()"]
        S1 --> LC["LangChainInstrumentor / graph nodes"]
        S1 --> LL["LiteLLMInstrumentor / tokens & cost"]
        R1["request: with_trace_context()"]
        R1 --> GI["graph.ainvoke() → All spans inherit context"]
    end

    App -->|OpenTelemetry HTTP/gRPC| Phoenix

    subgraph Phoenix["Phoenix Server :6006"]
        direction TB
        P1[Trace storage - SQLite]
        P2[UI: traces, sessions, tokens, costs]
        P3[Prompt playground]
        P4[Evaluation framework]
    end

    style App fill:#eff6ff,stroke:#2563eb,color:#1e3a5f
    style Phoenix fill:#fff7ed,stroke:#ea580c,color:#7c2d12
```

---

## Distributed Tracing (W3C Trace Context)

The Retrieval Agent supports **W3C Trace Context propagation** via the `traceparent` header. This enables end-to-end distributed tracing across services.

### How It Works

```mermaid
flowchart TB
    subgraph Upstream["Upstream Service (GlassBox BE, TypeScript)"]
        U1[UndiciInstrumentor / fetch]
        U2[Auto-adds traceparent header]
    end

    Upstream -->|"traceparent: 00-trace_id-span_id-01"| Agent

    subgraph Agent["Retrieval Agent (FastAPI)"]
        A1[FastAPIInstrumentor extracts traceparent]
        A2[All spans inherit upstream trace_id]
        A3[Single trace spans both services]
    end

    Agent --> Phoenix

    subgraph Phoenix["Phoenix UI"]
        P1["📊 Single trace showing:"]
        P2["GlassBox BE → Retrieval Agent → LLM calls"]
    end

    style Upstream fill:#ecfdf5,stroke:#059669,color:#064e3b
    style Agent fill:#eff6ff,stroke:#2563eb,color:#1e3a5f
    style Phoenix fill:#fff7ed,stroke:#ea580c,color:#7c2d12
```

### For Upstream Services (Callers)

To have your traces flow through to the Retrieval Agent, send the `traceparent` header:

**TypeScript/Node.js (with OpenTelemetry):**

```typescript
// Using UndiciInstrumentation (recommended for Node.js fetch)
import { UndiciInstrumentation } from '@opentelemetry/instrumentation-undici';

// This automatically adds traceparent to all fetch() calls
new UndiciInstrumentation().enable();

// Your fetch call will now include traceparent header automatically
const response = await fetch('http://retrieval-agent:8001/api/internal/query', {
  method: 'POST',
  body: JSON.stringify({ query: 'What billing plans exist?' }),
});
```

**Python (with OpenTelemetry):**

```python
from opentelemetry.propagate import inject

headers = {}
inject(headers)  # Adds traceparent header

response = await httpx.post(
    "http://retrieval-agent:8001/api/internal/query",
    json={"query": "What billing plans exist?"},
    headers=headers,  # traceparent included
)
```

**Manual (any language):**

```bash
# W3C Trace Context format: version-trace_id-parent_id-flags
curl -X POST "http://localhost:${AGENT_PORT:-8001}/api/internal/query" \
  -H "Content-Type: application/json" \
  -H "traceparent: 00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01" \
  -d '{"query": "What billing plans are available?"}'
```

### traceparent Header Format

```
traceparent: 00-<trace_id>-<parent_id>-<flags>
             │   │          │          │
             │   │          │          └─ Flags (01 = sampled)
             │   │          └─ Parent span ID (16 hex chars)
             │   └─ Trace ID (32 hex chars)
             └─ Version (always 00)

Example: 00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01
```

### What Gets Propagated

When the Retrieval Agent receives a `traceparent` header:

| Attribute | Behavior |
|-----------|----------|
| **Trace ID** | Inherited from upstream (same trace across services) |
| **Parent Span** | Retrieval Agent spans become children of upstream span |
| **Sampling** | Respects upstream sampling decision |
| **All child spans** | LangGraph nodes, LLM calls, HTTP requests inherit trace |

### Verification

To verify traceparent propagation is working:

1. Check logs for: `fastapi_instrumented feature=traceparent_propagation`
2. In Phoenix UI, traces from upstream should show as a single trace tree
3. The trace_id in Retrieval Agent spans should match the upstream trace_id

### correlation_id as a span attribute

Every span emitted by the Retrieval Agent is stamped with the inbound
`X-Correlation-ID` as the `correlation_id` span attribute. This is the same
id that appears in structlog output and in `scripts/trace_correlation.sh`,
so logs ↔ traces can be linked with one query.

Implementation: `CorrelationIdSpanProcessor`
(`src/retrieval_agent/observability/correlation_processor.py`) runs on
`SpanProcessor.on_start`, so auto-instrumented LangChain, LiteLLM, and HTTPX
spans are covered automatically — no per-call `set_attribute` needed.

Phoenix UI filter:

```
attributes['correlation_id'] == '<id-from-logs>'
```

This does not replace `session.id` (populated by `using_session()` /
`with_trace_context(session_id=...)`); they serve different scopes —
`session.id` groups a full conversation, `correlation_id` pins one request.

---

## Integration Details

### Startup Registration

At application startup (`server.py`), we register Phoenix tracing:

```python
from retrieval_agent.observability import register_tracing

# In lifespan - with optional privacy controls:
register_tracing(
    hide_inputs=False,       # Set True to hide PII in inputs
    hide_outputs=False,      # Set True to hide PII in outputs
    hide_input_images=True,  # Always hide base64 images
)
```

This:
1. Creates an OpenTelemetry TracerProvider
2. Configures export to Phoenix (via `OBSERVABILITY__ENDPOINT`)
3. Auto-instruments LangChain/LangGraph via `LangChainInstrumentor`
4. Auto-instruments LiteLLM via `LiteLLMInstrumentor` (for token/cost tracking)
5. Creates OITracer for custom decorators (`@chain`, `@tool`, etc.)

### Setting Trace Context

Use `with_trace_context()` to set request-level attributes:

```python
from retrieval_agent.observability import with_trace_context

with with_trace_context(
    user_id="user-123",
    session_id="conv-abc",
    tags=["production", "dept:legal"],
    metadata={"department": "legal"},
):
    result = await graph.ainvoke(state, config=config)
```

**Attributes propagate to ALL nested spans** including:
- LangGraph nodes (agent, tools, reflect, direct_response, finalize)
- LLM calls (via LiteLLM)
- HTTP requests (via HTTPX)

---

## Decorators for Custom Functions

Phoenix auto-instruments LangChain/LangGraph, but for **custom functions** that aren't automatically traced, use these decorators:

### `@chain` - Data Processing Pipelines

```python
from retrieval_agent.observability import chain

@chain(name="process-documents")
async def process_docs(docs: list) -> list:
    return [transform(d) for d in docs]
```

### `@tool` - External API/Tool Calls

```python
from retrieval_agent.observability import tool

@tool(name="fetch-weather", description="Fetch weather for a city")
async def get_weather(city: str) -> dict:
    return await weather_api.get(city)
```

### `@llm` - Custom LLM Calls

```python
from retrieval_agent.observability import llm

@llm(name="custom-llm")
async def call_custom_llm(prompt: str) -> str:
    # For LLM calls not auto-instrumented
    return await my_custom_llm.generate(prompt)
```

### `@agent` - Agent Reasoning Blocks

```python
from retrieval_agent.observability import agent

@agent(name="planner")
async def decide_next_action(state: dict) -> str:
    return analyze_and_decide(state)
```

### When to Use Decorators vs Auto-Instrumentation

| Scenario | Use |
|----------|-----|
| LangGraph node functions | **Auto-instrumented** (no decorator needed) |
| LLM calls via LiteLLM/LangChain | **Auto-instrumented** |
| Custom data processing | `@chain` |
| External API calls | `@tool` |
| Custom LLM wrapper | `@llm` |
| Agent decision logic outside LangGraph | `@agent` |

---

## Context Managers

### `with_trace_context()` - Set All Attributes

```python
with with_trace_context(
    user_id="user-123",
    session_id="conv-abc",
    tags=["production"],
    metadata={"key": "value"},
):
    await graph.ainvoke(...)
```

### `suppress_tracing()` - Pause Tracing

```python
from retrieval_agent.observability import suppress_tracing

with suppress_tracing():
    # Health checks, internal bookkeeping - not traced
    result = internal_health_check()
```

### `capture_span_context()` - Get Span ID for Annotations

```python
from retrieval_agent.observability import capture_span_context, add_annotation

with capture_span_context() as capture:
    result = await graph.ainvoke(state)
    span_id = capture.get_last_span_id()

# Later, add user feedback or LLM evaluation
add_annotation(
    span_id=span_id,
    name="user-feedback",
    label="thumbs_up",
    explanation="User found response helpful",
)
```

### Individual Attribute Setters

```python
from retrieval_agent.observability import (
    using_session,
    using_user,
    using_metadata_ctx,
    using_tags_ctx,
)

with using_session("conv-123"):
    await graph.ainvoke(...)

with using_user("user-abc"):
    await graph.ainvoke(...)

with using_tags_ctx(["env:prod", "priority:high"]):
    await graph.ainvoke(...)
```

---

## Annotations & Evaluations

Phoenix supports adding feedback and evaluations to spans:

### Human Feedback

```python
from retrieval_agent.observability import add_annotation

add_annotation(
    span_id=span_id,
    name="user-feedback",
    label="thumbs_up",            # Categorical
    explanation="User approved",
    annotator_kind="HUMAN",
)
```

### LLM-as-Judge Evaluations

```python
from retrieval_agent.observability import add_evaluation

add_evaluation(
    span_id=span_id,
    name="relevance",
    score=0.85,                   # Numeric
    label="relevant",             # Categorical
    explanation="Response directly addresses the user's question",
)
```

### Simple Score

```python
from retrieval_agent.observability import add_score

add_score(
    name="quality",
    value=4.5,
    span_id=span_id,
    comment="High quality response",
)
```

---

## RAG Evaluation Pipeline

See [docs/evaluation/](../evaluation/) for full evaluation documentation:

- [EVALUATION_LOGIC.md](../evaluation/evaluation-logic.md) — Evaluators, metrics, and CLI reference
- [PIPELINE_USAGE.md](../evaluation/pipeline-usage.md) — Usage guide and workflows

---

## Privacy Controls (TraceConfig)

Control what gets traced for PII protection:

```python
register_tracing(
    hide_inputs=True,          # Mask ALL input data
    hide_outputs=True,         # Mask ALL output data
    hide_input_messages=True,  # Mask message content specifically
    hide_output_messages=True, # Mask response messages
    hide_input_images=True,    # Mask base64 images (recommended)
    hide_input_text=True,      # Mask text in tool inputs
    base64_image_max_length=1000,  # Truncate large images
)
```

---

## What Gets Traced Automatically

Phoenix with OpenInference traces:

| Component | Instrumentor | What's Captured |
|-----------|--------------|-----------------|
| LangGraph nodes | `LangChainInstrumentor` | Input state, output state, timing, errors |
| LLM calls (LangChain) | `LangChainInstrumentor` | Model, messages, completion, latency |
| LLM calls (LiteLLM) | `LiteLLMInstrumentor` | Model, messages, **tokens**, **cost**, latency |
| Embeddings | `LangChainInstrumentor` | Model, dimensions, document count |
| Retrieval | `LangChainInstrumentor` | Query, documents, relevance scores |
| Tool calls | `LangChainInstrumentor` | Tool name, inputs, outputs |

**Token & Cost Tracking**: The `LiteLLMInstrumentor` automatically captures:
- `llm.token_count.prompt` - Input tokens
- `llm.token_count.completion` - Output tokens  
- `llm.token_count.total` - Total tokens
- `llm.cost.total` - Cost per call (based on LiteLLM pricing tables)

**No manual decorators needed for LangChain/LangGraph!**

---

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `OBSERVABILITY__ENDPOINT` | `http://localhost:6006/v1/traces` | Phoenix OTLP endpoint |
| `OBSERVABILITY__PROJECT_NAME` | `retrieval-agent` | Project name for grouping traces |
| `OBSERVABILITY__BATCH` | `true` | Batch spans for efficiency |
| `OBSERVABILITY__ENABLED` | `true` | Enable/disable tracing |
| `OBSERVABILITY__TRACE_CONTENT` | `true` | `true`=log everything (dev), `false`=metadata only (prod) |

### Content Logging (Dev vs Prod)

Similar to Traceloop's `TRACELOOP_TRACE_CONTENT` setting:

```bash
# Dev/QA - Log everything for debugging
OBSERVABILITY__TRACE_CONTENT=true

# Production - Metadata only (no PII, tokens/latency/cost still logged)
OBSERVABILITY__TRACE_CONTENT=false
```

| `OBSERVABILITY__TRACE_CONTENT` | What's Logged | Use Case |
|------------------------|---------------|----------|
| `true` (default) | Full inputs, outputs, prompts, documents | Dev/QA debugging |
| `false` | Tokens, latency, cost, model, span hierarchy | Production (no PII) |

---

## Docker Compose Setup

Phoenix runs as a single container:

```yaml
phoenix:
  image: arizephoenix/phoenix:latest
  container_name: phoenix
  ports:
    - "6006:6006"    # UI and HTTP traces
    - "4317:4317"    # gRPC traces (optional)
  environment:
    PHOENIX_WORKING_DIR: /phoenix_data
  volumes:
    - phoenix-data:/phoenix_data
```

Start with:
```bash
make phoenix-up
```

---

## API Reference

### Module Exports

```python
from retrieval_agent.observability import (
    # Config
    is_enabled,          # Check if tracing is enabled
    is_available,        # Check if Phoenix packages installed
    
    # Client lifecycle
    register_tracing,    # Initialize tracing (call at startup)
    shutdown,            # Clean shutdown (call at app exit)
    flush,               # Force flush pending spans
    
    # Decorators (for custom functions)
    chain,               # Trace data pipelines
    tool,                # Trace tool/API calls
    llm,                 # Trace LLM calls
    agent,               # Trace agent reasoning
    
    # Context managers
    with_trace_context,  # Set user/session/tags
    suppress_tracing,    # Pause tracing
    capture_span_context,# Get span ID for annotations
    using_session,       # Set session only
    using_user,          # Set user only
    using_tags_ctx,      # Set tags only
    using_metadata_ctx,  # Set metadata only
    
    # Annotations
    add_annotation,      # Add human/LLM feedback
    add_evaluation,      # Add LLM-as-judge scores
    add_score,           # Simple score helper
)
```

---

## Best Practices

### 1. Always Set Trace Context at Entry Points

```python
async def handle_query(request):
    with with_trace_context(
        user_id=request.user_id,
        session_id=request.conversation_id,
        tags=build_tags(request),
    ):
        return await process_query(request)
```

### 2. Use Meaningful Tags

Tags are searchable in Phoenix UI:

```python
tags = [
    f"env:{environment}",
    f"dept:{department}",
    f"source:{data_source}",
    "production",  # or "development"
]
```

### 3. Use Decorators for Non-Instrumented Code Only

LangGraph nodes are auto-instrumented. Only add decorators to:
- Custom utility functions
- External API wrappers
- Custom LLM clients not using LangChain

### 4. Enable Privacy Controls in Production

```python
register_tracing(
    hide_inputs=True,
    hide_outputs=True,
)
```

### 5. Capture Span IDs for Async Feedback

```python
# At request time
with capture_span_context() as capture:
    result = await graph.ainvoke(state)
    span_id = capture.get_last_span_id()
    # Store span_id in response/session for later feedback

# Later (e.g., when user clicks thumbs up)
add_annotation(span_id=stored_span_id, name="feedback", label="positive")
```

### 6. Graceful Shutdown

Always flush traces before shutdown:

```python
from retrieval_agent.observability import flush, shutdown

# In lifespan cleanup:
flush()    # Ensure pending spans are sent
shutdown() # Clean termination
```

---

## Comparison: Phoenix vs Langfuse

| Aspect | Phoenix | Langfuse V3 |
|--------|---------|-------------|
| **Self-hosting** | Single container | 5+ containers (PG, ClickHouse, Redis, S3, Worker) |
| **Database** | Built-in SQLite | External PostgreSQL + ClickHouse |
| **Setup time** | ~1 minute | ~30+ minutes |
| **API keys** | Not required | Required |
| **Auto-instrumentation** | ✅ Native via OpenInference | ❌ Needs callbacks |
| **Decorators** | ✅ `@chain`, `@tool`, `@llm`, `@agent` | ✅ `@observe` |
| **Privacy controls** | ✅ TraceConfig | ❌ Manual |
| **OTEL support** | ✅ Native | ✅ SDK 3.x only |
| **License** | Elastic License 2.0 | MIT |

---

## Troubleshooting

### Traces Not Appearing

1. **Check Phoenix is running:**
   ```bash
   make phoenix-status
   ```

2. **Verify endpoint:**
   ```bash
   curl http://localhost:6006/healthz
   ```

3. **Check register_tracing() was called:**
   Look for log message: `Phoenix tracing initialized`

4. **Verify environment:**
   ```bash
   echo $OBSERVABILITY__ENDPOINT
   ```

### High Latency

- Use batch mode (default): spans are batched and sent periodically
- Check network connectivity to Phoenix server
- Consider running Phoenix on the same host as the agent

### Missing User/Session Context

Ensure `with_trace_context()` is called BEFORE `graph.ainvoke()`:

```python
# ✅ Correct
with with_trace_context(user_id="..."):
    await graph.ainvoke(...)

# ❌ Wrong - context not propagated
await graph.ainvoke(...)  # No trace context
```

### Decorators Not Working

Decorators require `register_tracing()` to be called first:

```python
# ✅ Correct order
register_tracing()  # First!

@chain(name="my-chain")
def process(data): ...

# ❌ Wrong - tracer not initialized
@chain(name="my-chain")  # Returns no-op
def process(data): ...

register_tracing()  # Too late!
```
