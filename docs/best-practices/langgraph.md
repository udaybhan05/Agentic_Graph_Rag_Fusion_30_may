# LangGraph Best Practices for FastAPI Integration

> **Version**: LangGraph 1.0.6+, langgraph-checkpoint 4.0.0, langgraph-sdk 0.3.3
> **Project**: Retrieval Agent (current lean architecture)
>
> Current graph shape: `conversational_gate → {direct_response | (agent ↔ tools↔reflect)* → finalize + judge}`. The ReAct loop uses a **deterministic** `reflect` node (formats tool errors for the next agent turn), and a **parallel adaptive judge** runs alongside `finalize` for confidence / grounding. Older revisions of this guide referenced an LLM-based `reflect` and a separate `verify` node — those are gone. Code snippets below have been updated to match.

## Table of Contents
1. [FastAPI + LangGraph Integration](#fastapi--langgraph-integration)
2. [Streaming Patterns (SSE)](#streaming-patterns-sse)
3. [State Management](#state-management)
4. [Runtime Context & Dependency Injection](#runtime-context--dependency-injection)
5. [Structured Output with Instructor](#structured-output-with-instructor)
6. [Checkpointing & Memory](#checkpointing--memory)
7. [Performance & Caching](#performance--caching)
8. [Error Handling & Retries](#error-handling--retries)
9. [Type Safety](#type-safety)
10. [Testing Strategies](#testing-strategies)
11. [Production Patterns](#production-patterns)
12. [Key Learnings & Gotchas](#key-learnings--gotchas)
13. [Quick Reference](#quick-reference)

---

## FastAPI + LangGraph Integration

### Basic Integration Pattern

```python
from fastapi import FastAPI
from langgraph.graph import StateGraph
from langgraph.checkpoint.memory import InMemorySaver
from sse_starlette.sse import EventSourceResponse

app = FastAPI()
checkpointer = InMemorySaver()

# Compile graph once at startup
graph = (
    StateGraph(State)
    .add_node("agent", agent_node)
    .add_node("tools", tool_node)
    .add_node("reflect", reflect_node)
    .add_edge("tools", "reflect")
    .add_edge("reflect", "agent")
    .set_entry_point("agent")
    .compile(checkpointer=checkpointer)
)

@app.post("/api/internal/query")
async def query(request: QueryRequest):
    config = {"configurable": {"thread_id": request.conversation_id}}
    result = await graph.ainvoke(
        {"query": request.query, "messages": []},
        config=config,
    )
    return {"answer": result["generation"].answer}
```

### Lifespan for Resource Management

```python
from contextlib import asynccontextmanager
from langgraph.store.memory import InMemoryStore

store = InMemoryStore()

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: initialize resources
    await init_checkpointer()
    yield
    # Shutdown: cleanup
    await cleanup_checkpointer()
    await cleanup_resources()

app = FastAPI(lifespan=lifespan)
```

---

## Streaming Patterns (SSE)

### Native LangGraph Streaming with SSE

LangGraph supports multiple stream modes that map to SSE events:

| Stream Mode | SSE Event Type | Description |
|-------------|----------------|-------------|
| `updates` | `node_update` | Node-by-node outputs |
| `values` | `state` | Full state after each step |
| `messages` | `message` | LLM token-by-token (auto!) |
| `custom` | `custom` | User-defined via StreamWriter |
| `tasks` | `task_start`, `task_end` | Task lifecycle |
| `debug` | `debug` | Full debugging info |

### SSE Endpoint Implementation (Our Approach)

```python
@app.post("/copilot")
async def query_stream(request: QueryRequest):
    async def event_generator():
        config = {"configurable": {"thread_id": conversation_id}}
        
        async for state_update in graph.astream(
            initial_state,
            config=config,
            context=app_context,  # Native context injection
            stream_mode="updates",  # Node-by-node
        ):
            for node_name, node_output in state_update.items():
                yield {"event": "node_start", "data": f'{{"node": "{node_name}"}}'}
                
                if node_name == "retrieve":
                    # Stream individual sources
                    for result in node_output.get("weaviate_results", []):
                        yield {"event": "source", "data": result.model_dump_json()}
                
                elif node_name == "generate":
                    generation = node_output.get("generation")
                    if generation:
                        yield {"event": "token", "data": generation.answer}
                
                yield {"event": "node_end", "data": f'{{"node": "{node_name}"}}'}
        
        yield {"event": "done", "data": "complete"}
    
    return EventSourceResponse(event_generator())
```

### Emit Custom Events from Nodes

Use `get_stream_writer()` to emit progress events:

```python
from langgraph.config import get_stream_writer

async def tool_node(state: State) -> dict:
    writer = get_stream_writer()
    
    # Emit progress
    writer({"type": "retrieval_start", "sources": ["weaviate", "neo4j"]})
    
    results = await fetch_results(state["query"])
    
    # Emit completion
    writer({"type": "retrieval_complete", "count": len(results)})
    
    return {"results": results}
```

---

## State Management

### Using add_messages Reducer

```python
from typing import Annotated, TypedDict
from langgraph.graph.message import add_messages
from langchain_core.messages import BaseMessage, HumanMessage, AIMessage

class State(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]  # Auto-dedupes by ID
    query: str
    results: list[dict]
```

### Custom Reducers

```python
import operator

def accumulate_errors(current: list[str], new: list[str]) -> list[str]:
    """Custom reducer to accumulate errors."""
    return current + new

class State(TypedDict):
    # Accumulate from parallel nodes
    all_results: Annotated[list[dict], operator.add]
    
    # Track errors
    errors: Annotated[list[str], accumulate_errors]
```

---

## Runtime Context & Dependency Injection

### Implementation (Native context_schema)

```python
# src/retrieval_agent/graph/context.py
from dataclasses import dataclass

@dataclass(frozen=True, slots=True)
class AppContext:
    """Application context injected via Runtime."""
    kb_client: KnowledgeBaseClient
    llm_generator: LLMGenerator
    user_id: str = ""
    department: str = ""
    role: str = ""
```

### Using in Nodes

```python
from langgraph.runtime import Runtime

async def agent_node(state: State, runtime: Runtime[AppContext]) -> dict:
    # Direct typed access - no extraction needed
    generator = runtime.context.llm_generator
    
    decision = await generator.generate_structured(...)
    return {"action": decision.action}
```

### Graph Definition

```python
from langgraph.graph import StateGraph

# Define graph with context schema
graph = StateGraph(State, context_schema=AppContext)

# Invoke with native context parameter
result = await graph.ainvoke(
    {"query": "..."},
    config={"configurable": {"thread_id": "..."}},
    context=AppContext(kb_client=client, llm_generator=generator),
)
```

---

## Structured Output with Instructor

### Why Instructor?

| Method | Performance | Returns | Auto-Retry |
|--------|-------------|---------|------------|
| Native LiteLLM `response_format` | Slower | JSON string | ❌ Manual |
| **Instructor** | Faster | Pydantic model | ✅ Built-in |

Instructor is significantly faster and returns typed objects directly!

### Implementation

```python
import instructor
import litellm
from pydantic import BaseModel, Field
from typing import Literal

# Initialize once (in LLMGenerator.__init__)
client = instructor.from_litellm(litellm.acompletion, mode=instructor.Mode.JSON)

class ReflectionDecision(BaseModel):
    summary: str = Field(description="Summary of tool results so far")
    needs_more: bool = Field(description="Whether more tool calls are needed")
    reasoning: str = Field(description="Why this decision")

# Use in generate_structured method
result = await client.chat.completions.create(
    model="vertex_ai/gemini-2.5-flash",
    messages=messages,
    response_model=ReflectionDecision,
    max_retries=2,  # Auto-retry on validation failure
    **vertex_kwargs,
)
# result is already a typed ReflectionDecision!
```

### Structured Output for Decisions

```python
class ReflectionDecision(BaseModel):
    summary: str = Field(description="Summary of tool results so far")
    needs_more: bool = Field(description="Whether more tool calls are needed")
    reasoning: str = Field(description="Why this decision")

# Our current retrieval-agent `reflect` node is deterministic — it summarises
# tool errors / empties for the next agent turn without an LLM call. When you
# DO need an LLM-driven reflector elsewhere, structured output via Instructor
# looks like this:
async def llm_reflect(state: State) -> dict:
    decision = await generator.generate_structured(
        response_model=ReflectionDecision,
        prompt=build_reflection_prompt(state["messages"]),
    )
    return {"reflection": decision.summary}
```

---

## Checkpointing & Memory

### Thread-Based Conversations

```python
from langgraph.checkpoint.memory import InMemorySaver
# Production options:
# from langgraph.checkpoint.postgres import PostgresSaver
# from langgraph.checkpoint.sqlite import SqliteSaver

checkpointer = InMemorySaver()
graph = StateGraph(State).compile(checkpointer=checkpointer)

# Each thread_id maintains separate conversation
config = {"configurable": {"thread_id": f"conv-{uuid4().hex[:12]}"}}
```

### Our Backend Selection Logic

```python
# src/retrieval_agent/graph/checkpointer.py
# Config is read via Settings (Pydantic) with __-delimited env vars:
# CHECKPOINTER__BACKEND, CHECKPOINTER__POSTGRES_URL, CHECKPOINTER__SQLITE_PATH
async def init_checkpointer():
    settings = get_settings()
    cfg = settings.checkpointer
    backend = cfg.backend  # from CHECKPOINTER__BACKEND or configs/infra.yaml
    
    if backend == "memory":
        return MemorySaver()
    elif backend == "sqlite":
        return SqliteSaver.from_conn_string(cfg.sqlite_path)
    elif backend == "postgres":
        return await AsyncPostgresSaver.from_conn_string(cfg.postgres_url)
```

### Cross-Thread Memory with Store

```python
from langgraph.store.memory import InMemoryStore

store = InMemoryStore()

graph = StateGraph(State).compile(
    checkpointer=checkpointer,
    store=store,
)

# In nodes, access via runtime
def memory_node(state: State, runtime: Runtime) -> dict:
    runtime.store.put(("users", user_id), "preferences", {"last_topic": "..."})
    memories = runtime.store.search(("conversations", user_id), query=state["query"])
    return {"context": [m.value for m in memories]}
```

---

## Performance & Caching

### Node-Level Caching (Native LangGraph)

```python
from langgraph.types import CachePolicy

graph.add_node(
    "tools",
    tool_node,
    cache_policy=CachePolicy(ttl=3600),  # 1 hour
)
```

### Node-Level Retry (Native LangGraph)

```python
from langgraph.types import RetryPolicy

graph.add_node(
    "agent",
    agent_node,
    retry_policy=RetryPolicy(
        initial_interval=1.0,
        backoff_factor=2.0,
        max_attempts=3,
    ),
)
```

### Our Pre-Defined Policies

```python
# Retry policies (configured inline in retrieval_graph.py)

RETRIEVAL_RETRY_POLICY = RetryPolicy(
    max_attempts=3,
    initial_interval=0.5,
    backoff_factor=2.0,
    max_interval=10.0,
)

LLM_RETRY_POLICY = RetryPolicy(
    max_attempts=3,
    initial_interval=1.0,
    backoff_factor=2.0,
    max_interval=30.0,
)

LLM_HEALTH_CACHE_POLICY = CachePolicy(ttl=3600)  # 1 hour
```

### Two-Layer Retry Design

We use **defense in depth** with two distinct retry layers:

| Layer | Location | Handles | Example Failures |
|-------|----------|---------|------------------|
| **HTTP Client** | `http_client.py` | Network transient | Connection drops, 502/503/504 |
| **LangGraph Node** | `retrieval_graph.py` | Application-level | LLM rate limits, parsing errors |

**Why both?** Each layer handles genuinely different failure modes:
- HTTP retries recover from infrastructure blips (KB server restart, network hiccup)
- Node retries recover from application errors (LLM returned invalid JSON, timeout)

**Worst case for retrieval**: 3 HTTP retries × 3 node retries = 9 attempts. This is acceptable because:
1. HTTP retries are fast (0.5s backoff) for transient issues
2. Node retries use jitter to prevent thundering herd
3. 4xx errors skip HTTP retry (no multiplication for bad requests)

```mermaid
flowchart TB
    subgraph LangGraph["tool_node (LangGraph retry: 3 attempts)"]
        subgraph HTTP["HTTP request (httpx retry: 3 attempts)"]
            A[Request] -->|Network failure?| B[Retry with backoff]
        end
        HTTP -->|Node exception?| C[Retry entire node]
    end

    style LangGraph fill:#eff6ff,stroke:#2563eb,color:#1e3a5f
    style HTTP fill:#fff7ed,stroke:#ea580c,color:#7c2d12
```

---

## Error Handling & Retries

### Graceful Degradation Pattern

```python
async def tool_execution(state: State, config: RunnableConfig) -> dict:
    errors: list[str] = []
    results: list[Result] = []
    
    # Parallel search with individual error handling
    tasks = await asyncio.gather(*search_tasks, return_exceptions=True)
    
    for i, result in enumerate(tasks):
        if isinstance(result, Exception):
            errors.append(f"Source {i} failed: {result}")
            logger.error("retrieval_failed", source=i, error=str(result))
        elif isinstance(result, Failure):
            errors.append(result.error)
        elif isinstance(result, Success):
            results.extend(result.value)
    
    # Continue even with partial results
    return {"results": results, "errors": errors}
```

### SSE Error Handling

```python
async def event_generator():
    try:
        async for chunk in graph.astream(...):
            yield {"event": "update", "data": "..."}
        yield {"event": "done", "data": "complete"}
    except Exception as e:
        # Always send error event, never crash SSE
        logger.error("stream_failed", error=str(e))
        yield {"event": "error", "data": str(e)}
        yield {"event": "done", "data": "error"}
```

---

## Type Safety

### RunnableConfig Type for Nodes

```python
from langchain_core.runnables import RunnableConfig

async def my_node(
    state: RetrievalState,
    config: RunnableConfig | None = None,  # Correct type!
) -> dict[str, Any]:
    ...
```

**Warning**: Using `dict[str, Any]` instead of `RunnableConfig` triggers:
```
UserWarning: The 'config' parameter should be typed as 'RunnableConfig'
```

### Typed State with Full IDE Support

```python
from typing import Annotated, TypedDict

class RetrievalState(TypedDict):
    query: str
    messages: Annotated[list[BaseMessage], add_messages]
    errors: Annotated[list[str], accumulate_errors]
    user_context: UserContext
    tools: list[dict]
    ag_ui: dict
    tool_rounds: Annotated[int, increment_tool_rounds]
    execution_meta: ExecutionMeta
```

---

## Testing Strategies

### Unit Testing Nodes

```python
import pytest
from unittest.mock import AsyncMock

@pytest.fixture
def mock_generator():
    gen = AsyncMock(spec=LLMGenerator)
    gen.generate_structured.return_value = ReflectionDecision(
        summary="Greeting detected", needs_more=False, reasoning="No tools needed"
    )
    return gen

async def test_agent_responds_to_greeting(mock_generator):
    state = {"query": "hi", "messages": []}
    result = await agent_node(state, config={"configurable": {"context": ...}})
    assert not result.get("tool_calls")
```

### Integration Testing Graph

```python
async def test_full_pipeline():
    graph = compile_retrieval_graph(use_memory=False)
    
    result = await graph.ainvoke(
        create_initial_state(query="What billing plans exist?"),
        config={"configurable": {"thread_id": "test-1"}},
    )
    
    assert result["generation"] is not None
    assert "billing" in result["generation"].answer.lower()
```

---

## Production Patterns

### Recommended Architecture

```mermaid
flowchart TB
    subgraph FastAPI["FastAPI App"]
        direction TB
        L[lifespan: init_checkpointer, cleanup_resources]
    end

    FastAPI --> Q["/api/internal/query (invoke)"]
    FastAPI --> S["/copilot (AG-UI SSE)"]
    FastAPI --> H["/api/internal/health"]

    Q --> G
    S --> G

    subgraph G["Compiled StateGraph"]
        direction TB
        CP[checkpointer + store + retry_policy]
    end

    G -->|conversational| DR[direct_response LLM]
    G -->|substantive| AG[agent LLM + bind_tools]
    AG -->|tool_calls| TOOLS[tools node]
    TOOLS --> REFLECT[reflect node — deterministic]
    REFLECT --> AG
    AG -->|final text| FINALIZE[finalize + parallel judge]
    DR --> FINALIZE
    FINALIZE --> E((END))

    style FastAPI fill:#ecfdf5,stroke:#059669,color:#064e3b
    style G fill:#faf5ff,stroke:#7c3aed,color:#4c1d95
    style DR fill:#0369a1,color:#fff,stroke:#075985
    style AG fill:#1e40af,color:#fff,stroke:#1e3a8a
    style TOOLS fill:#b45309,color:#fff,stroke:#92400e
    style REFLECT fill:#6d28d9,color:#fff,stroke:#5b21b6
    style FINALIZE fill:#047857,color:#fff,stroke:#065f46
```

---

## Key Learnings & Gotchas

### 1. Structured Output: Instructor > Native LiteLLM

**Finding**: LiteLLM supports `response_format=PydanticModel` natively, but Instructor is:
- Significantly faster in practice
- Returns typed Pydantic model directly (no `model_validate_json()` needed)
- Built-in retry with validation feedback

**Recommendation**: Use Instructor for all structured output.

### 2. Node Config Parameter Must Be RunnableConfig

```python
# ❌ Wrong - causes UserWarning
async def my_node(state: State, config: dict[str, Any] | None = None):

# ✅ Correct
from langchain_core.runnables import RunnableConfig
async def my_node(state: State, config: RunnableConfig | None = None):
```

### 3. SSE Must Never Crash

Always wrap streaming in try/except and send error events:
```python
try:
    async for chunk in graph.astream(...):
        yield {"event": "update", "data": "..."}
except Exception as e:
    yield {"event": "error", "data": str(e)}  # Client knows something failed
    yield {"event": "done", "data": "error"}   # Client knows stream ended
```

### 4. Checkpointer Must Be Initialized Before Graph Compilation

```python
# ❌ Wrong - graph compiled before checkpointer ready
graph = compile_retrieval_graph()
await init_checkpointer()  # Too late!

# ✅ Correct - in lifespan
@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_checkpointer()
    yield
    await cleanup_checkpointer()
```

### 5. Native Runtime Context for Dependency Injection

```python
from langgraph.runtime import Runtime

async def my_node(state: State, runtime: Runtime[AppContext]) -> dict:
    # Direct typed access via context_schema
    generator = runtime.context.llm_generator
    return await generator.generate_structured(...)
```

### 6. Parallel Tasks with Error Isolation

```python
# Don't let one failure crash everything
results = await asyncio.gather(*tasks, return_exceptions=True)

for result in results:
    if isinstance(result, Exception):
        errors.append(str(result))
    elif isinstance(result, Success):
        good_results.extend(result.value)
    elif isinstance(result, Failure):
        errors.append(result.error)
```

### 7. Use TypedDict Over Pydantic for State

LangGraph works better with `TypedDict`:
```python
# ✅ Works with LangGraph reducers
class State(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]

# ⚠️ Pydantic BaseModel may have serialization issues with checkpointer
```

### 8. Enriched Query for Follow-ups

The agent planner should rewrite vague queries:
```
User: "What billing plans?"
Agent planner: retrieve with "What billing plans are available?"

User: "Tell me more"
Agent planner: retrieve with "Tell me more about billing plans" (enriched from history)
```

### 9. LLM-Driven Conditional Routing (Implemented)

Agent output determines routing via conditional edges:

```python
from langgraph.types import Command
from langgraph.runtime import Runtime

async def agent_node(
    state: State,
    runtime: Runtime[AppContext],
) -> dict:
    llm = runtime.context.llm_generator
    model = llm.get_model().bind_tools(runtime.context.tools)
    response = await model.ainvoke(state["messages"])
    return {"messages": [response]}
```

The agent node delegates routing to the LLM via `bind_tools()`. Conditional edges check for tool calls to decide between tools or finalize.

### 10. Stream Modes Can Be Combined

```python
async for chunk in graph.astream(
    state,
    config=config,
    stream_mode=["updates", "messages"],  # Multiple modes!
):
    mode, data = chunk  # Tuple when using multiple
```

---

## Quick Reference

### Graph Compilation

```python
graph = StateGraph(
    RetrievalState,
    context_schema=AppContext,
    output_schema=PublicState,
).compile(
    checkpointer=checkpointer,
)
```

### Node Definition

```python
async def agent_node(
    state: RetrievalState,
    config: RunnableConfig,
) -> dict:
    # Build tools from state, bind to LLM, call
    model = ChatLiteLLM(model=...).bind_tools(tools)
    response = await model.ainvoke(messages)
    return {"messages": [response]}
```

### ReAct Graph Pattern

```python
graph.add_node("agent", agent_node)
graph.add_node("tools", tool_node_fn)
graph.add_node("reflect", reflect_node)

graph.add_conditional_edges(START, route_entry)     # → agent or direct_response
graph.add_conditional_edges("agent", should_continue) # → tools or END
graph.add_edge("tools", "reflect")
graph.add_edge("reflect", "agent")
```
