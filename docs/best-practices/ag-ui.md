# AG-UI Best Practices (Backend Reference)

> **Updated**: February 2026
> **Library versions**: `ag-ui-protocol` 0.1.10, `ag-ui-langgraph` 0.0.24

## 1. Architecture Overview

The AG-UI protocol defines a standard for streaming agent interactions. Two packages are involved:

| Package | Purpose | Key Classes |
|---------|---------|-------------|
| `ag-ui-protocol` (`ag_ui`) | Protocol types, events, encoder | `RunAgentInput`, `Context`, `EventType`, `EventEncoder` |
| `ag-ui-langgraph` | LangGraph integration | `LangGraphAgent`, `langgraph_default_merge_state` |

```mermaid
sequenceDiagram
    participant Client as Consumer (CopilotKit / HTTP)
    participant Runtime as CopilotKit Runtime
    participant Endpoint as POST /copilot
    participant Agent as LangGraphAgent
    participant Graph as CompiledStateGraph

    Client->>Runtime: User message + tools + context
    Runtime->>Endpoint: RunAgentInput (SSE request)
    Endpoint->>Agent: agent.run(input_data)
    Agent->>Agent: merge_state(input → LangGraph state)
    Agent->>Graph: graph.astream_events(state, config)

    loop LangGraph execution
        Graph-->>Agent: on_chat_model_stream → token
        Agent-->>Endpoint: TEXT_MESSAGE_CONTENT event
        Graph-->>Agent: on_tool_start / on_tool_end
        Agent-->>Endpoint: TOOL_CALL_* events
    end

    Agent-->>Endpoint: RUN_FINISHED event
    Endpoint-->>Runtime: SSE stream complete
    Runtime-->>Client: Rendered response
```

## 2. Event Types

AG-UI defines 25 event types in 5 categories:

### Lifecycle Events

| Event | When | Notes |
|-------|------|-------|
| `RUN_STARTED` | Agent begins processing | Emitted by `agent.run()` |
| `RUN_FINISHED` | Agent completes | Final event in stream |
| `RUN_ERROR` | Unrecoverable error | Includes `message` and `code` |

### Message Events

| Event | When | Notes |
|-------|------|-------|
| `TEXT_MESSAGE_START` | New AI message begins | Contains `message_id` |
| `TEXT_MESSAGE_CONTENT` | Token streamed | Maps from `on_chat_model_stream` |
| `TEXT_MESSAGE_END` | Message complete | Finalizes the message |

### Tool Events

| Event | When | Notes |
|-------|------|-------|
| `TOOL_CALL_START` | Tool invocation begins | Contains `tool_call_id`, `tool_name` |
| `TOOL_CALL_ARGS` | Tool arguments streamed | Incremental JSON chunks |
| `TOOL_CALL_END` | Tool call complete | Arguments finalized |
| `TOOL_CALL_RESULT` | Tool result returned | Contains result string |

### State Events

| Event | When | Notes |
|-------|------|-------|
| `STATE_SNAPSHOT` | Full state broadcast | After each graph step |
| `STATE_DELTA` | Incremental state change | For efficient updates |
| `MESSAGES_SNAPSHOT` | Full message list | After each graph step |

### Custom Events

| Event | When | Notes |
|-------|------|-------|
| `CUSTOM` | Application-defined | Via `custom_events` in config |
| `STEP_STARTED` / `STEP_FINISHED` | Logical step boundaries | For progress tracking |

## 3. State Mapping: RunAgentInput → LangGraph State

```mermaid
flowchart LR
    subgraph RunAgentInput
        M[messages]
        T[tools]
        C[context]
        S[state]
        FP[forwarded_props]
        TID[thread_id]
    end

    subgraph LangGraph State
        SM[state.messages]
        ST[state.tools]
        AGUI["state['ag-ui'].context"]
        SS["state.{custom keys}"]
        UC["state.user_context"]
        CFG["config.thread_id"]
    end

    M -->|"langgraph_default_merge_state"| SM
    T -->|"auto-populated"| ST
    C -->|"auto-populated"| AGUI
    S -->|"merged into state"| SS
    FP -->|"get_stream_kwargs override"| UC
    TID -->|"create_thread_config"| CFG
```

### State Merge Behavior (`langgraph_default_merge_state`)

The library merges `RunAgentInput` fields into LangGraph state:

1. **`messages`** → Converted from AG-UI format to LangChain `BaseMessage` objects. Appended to the `messages` channel (uses `add_messages` reducer).
2. **`tools`** → Stored as-is in `state["tools"]` and `state["ag-ui"]["tools"]`.
3. **`context`** → Stored as **Pydantic `Context` objects** in `state["ag-ui"]["context"]`.
4. **`state`** → Custom keys from `RunAgentInput.state` are merged into the graph state (e.g., `state.documents`).
5. **`forwarded_props`** → Not auto-mapped. Must be manually bridged via `get_stream_kwargs` override.
6. **`thread_id`** → Passed via LangGraph `RunnableConfig` for checkpointer routing.

## 4. Extension Points

`LangGraphAgent` is designed to be extended. Three methods are the primary override targets:

### `get_stream_kwargs`

**Purpose**: Inject custom config/context into the LangGraph invocation.

```python
def get_stream_kwargs(self, agent_input: RunAgentInput) -> dict[str, Any]:
    """Override to inject AppContext and user_context into graph config."""
    kwargs = super().get_stream_kwargs(agent_input)

    # Bridge forwarded_props → user_context in graph input
    props = agent_input.forwarded_props or {}
    inp = kwargs.get("input", {})
    inp["user_context"] = {
        "user_id": props.get("user_id", ""),
        "department": props.get("department", ""),
        "role": props.get("role", ""),
    }
    kwargs["input"] = inp

    # Inject AppContext into RunnableConfig for node access
    config = kwargs.get("config", {})
    config["configurable"] = config.get("configurable", {})
    config["configurable"]["app_context"] = create_app_context(props)
    kwargs["config"] = config

    return kwargs
```

### `get_schema_keys`

**Purpose**: Control which state keys appear in `STATE_SNAPSHOT` / `MESSAGES_SNAPSHOT` events.

Override when your state contains non-serializable objects (HTTP clients, dataclasses):

```python
def get_schema_keys(self, config: Any) -> dict[str, list[str]]:
    """Exclude non-serializable keys from event snapshots."""
    return {
        "input": ["messages", "tools", "query"],
        "output": ["messages", "tools", "query"],
        "config": [],
        "context": [],
    }
```

### `_handle_single_event`

**Purpose**: Transform or filter LangGraph streaming events before they become AG-UI events.

Override to handle edge cases in the library's event translation:

```python
async def _handle_single_event(self, event, config):
    """Filter problematic events that crash the base implementation."""
    try:
        async for ag_ui_event in super()._handle_single_event(event, config):
            yield ag_ui_event
    except TypeError:
        # Workaround: base class crashes on raw tool outputs
        # where event["data"]["output"] is not a dict
        pass
```

## 5. Context vs forwarded_props

| Mechanism | Scope | Transport | Access Path |
|-----------|-------|-----------|-------------|
| `context` | **Per-message** | `RunAgentInput.context[]` | `state["ag-ui"]["context"]` |
| `forwarded_props` | **Per-session** | `RunAgentInput.forwarded_props` | via `get_stream_kwargs` override |

### Critical: `Context.value` is Always `str`

The AG-UI protocol defines `Context` as:

```python
class Context(ConfiguredBaseModel):
    description: str
    value: str  # ALWAYS a string — not dict, not Any
```

Structured payloads (e.g., `{"document_ids": ["doc-1"]}`) must be:
- **Serialized** to JSON string by the client: `JSON.stringify({document_ids: ["doc-1"]})`
- **Parsed** on the backend: `json.loads(context_item.value)`

```mermaid
flowchart LR
    Client["Client / useCopilotReadable"]
    Serialize["JSON.stringify(payload)"]
    Wire["Context.value = '{...}'"]
    Parse["json.loads(value)"]
    Dict["Python dict"]

    Client --> Serialize --> Wire --> Parse --> Dict
```

### Reading Context Items Correctly

Context items in `state["ag-ui"]["context"]` are **Pydantic objects at runtime**, **dicts after checkpoint deserialization**. Always handle both:

```python
def read_context_item(item) -> tuple[str, Any]:
    """Read description/value from a context item (Pydantic or dict)."""
    if isinstance(item, dict):
        desc = item.get("description", "")
        raw = item.get("value", "")
    else:
        desc = getattr(item, "description", "")
        raw = getattr(item, "value", "")

    # Parse JSON string values
    if isinstance(raw, str):
        try:
            return desc, json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return desc, raw
    return desc, raw
```

## 6. Multimodal Content Handling

### Images (AG-UI Message Content)

Images arrive as `BinaryInputContent` in AG-UI messages. The library converts them to LangChain `image_url` format automatically:

```
AG-UI BinaryInputContent → ag-ui-langgraph → HumanMessage(image_url) → LLM
```

No backend code needed for image handling.

### Documents (State Side-Channel)

Documents arrive via `RunAgentInput.state.documents` because CopilotKit does not forward `BinaryInputContent` to AG-UI agents. Backend must manually convert:

```
state.documents → _build_document_messages() → HumanMessage(image_url) → LLM
```

Wire format: documents are base64 strings with `{name, mime_type, content}` entries on `state.documents`. Conversion lives in `src/retrieval_agent/api/routes/copilot.py` (`_build_document_messages`).

## 7. Tool Integration

```mermaid
flowchart TB
    subgraph Client
        CD["Tool definitions / {name, description, parameters}"]
    end
    subgraph "AG-UI Agent"
        TL["state['tools']"]
        TS["state['ag-ui']['tools']"]
    end
    subgraph "Agent Node"
        BT["llm.bind_tools(tools)"]
    end
    subgraph LLM
        TC["Tool call decision"]
    end
    subgraph "Tool Node"
        TE["ToolNode execution"]
    end

    CD -->|"RunAgentInput.tools"| TL
    CD -->|"auto-populated"| TS
    TL -->|"read by agent planner"| BT
    BT --> TC
    TC -->|"AIMessage.tool_calls"| TE
    TE -->|"ToolMessage result"| LLM
```

### Tool Call Event Flow

1. LLM emits `AIMessage` with `tool_calls`
2. `ag-ui-langgraph` translates to `TOOL_CALL_START` → `TOOL_CALL_ARGS` (streamed) → `TOOL_CALL_END`
3. `ToolNode` executes the tool
4. Result wrapped as `ToolMessage`
5. `ag-ui-langgraph` emits `TOOL_CALL_RESULT`
6. Result feeds back to LLM for next iteration

## 8. Error Handling

### Stream-Level Errors

Use `RunErrorEvent` for errors that terminate the stream:

```python
from ag_ui.core.events import RunErrorEvent

error_event = RunErrorEvent(
    message="Knowledge base unavailable",
    code="CONNECTION_ERROR",
)
yield encoder.encode(error_event)
```

### Event-Level Errors

For non-fatal errors during streaming, continue the stream but include error context in the response.

### Error Codes

| Code | When |
|------|------|
| `HISTORY_NOT_FOUND` | Checkpoint mismatch (stale thread) |
| `CONNECTION_ERROR` | Knowledge base / external service down |
| `TIMEOUT_ERROR` | Request exceeded time limit |
| `VALUE_ERROR` | Unexpected data format |
| `INTERNAL_ERROR` | Catch-all for unhandled exceptions |

## 9. Thread Safety

### Problem: Mutable Instance State

`LangGraphAgent` stores mutable, request-scoped state on the instance:

```python
class LangGraphAgent:
    def __init__(self, ...):
        self.active_run = None           # overwritten each request
        self.messages_in_process = {}    # shared across requests
```

### Solution: Per-Request Agent Instantiation

Create the agent wrapper per-request. The compiled graph (expensive) is shared:

```python
# Module scope: compile once
graph = compile_retrieval_graph(checkpointer=checkpointer)

@app.post("/copilot")
async def endpoint(input_data: RunAgentInput, request: Request):
    # Per-request: cheap object creation, no shared mutable state
    agent = ContextAwareLangGraphAgent(
        name="retrieval-agent",
        graph=graph,  # shared, stateless
    )
    async for event in agent.run_with_context(input_data):
        yield encoder.encode(event)
```

**Why this is safe**: `CompiledStateGraph` is stateless — it receives state as input and produces state as output. All mutable state lives in the checkpointer (thread-safe by design) and in the agent wrapper (now per-request).

## 10. Known Library Quirks

### 1. Raw Tool Output TypeError

`_handle_single_event` in `ag-ui-langgraph` crashes when a tool returns a raw string instead of a dict. Workaround: wrap in `try/except TypeError`.

### 2. `messages_in_process` None Access

When `self.messages_in_process` is accessed with a key that doesn't exist, the library may raise `TypeError: 'NoneType' object is not a mapping`. This is another reason to use per-request agents.

### 3. Deprecation Warnings

`ag-ui-langgraph` 0.0.24 triggers `PendingDeprecationWarning` from `langchain_core` related to `RunnableConfig` usage. Suppress if needed:

```python
import warnings
warnings.filterwarnings("ignore", category=PendingDeprecationWarning, module="langchain_core")
```

### 4. `Context.value` Type

The protocol strictly types `Context.value` as `str`. Passing a dict will fail Pydantic validation in newer versions. Always serialize to JSON string on the client side.

### 5. State Snapshot Serialization

`StateSnapshotEvent` attempts to serialize the entire graph state. If state contains non-serializable objects (HTTP clients, generators), `get_schema_keys` must exclude them.

## 11. Version Pinning

| Package | Current | Notes |
|---------|---------|-------|
| `ag-ui-protocol` | 0.1.10 | Stable protocol types |
| `ag-ui-langgraph` | 0.0.24 | Pre-1.0 — expect breaking changes |
| `langgraph` | ≥0.2 | Checkpoint format evolves between versions |

**Upgrade strategy**: Pin exact versions in `pyproject.toml`. Test thoroughly before upgrading `ag-ui-langgraph` — the event translation layer and state merge logic change frequently.

## 12. Our Implementation Patterns

### What We Override

| Method | Why |
|--------|-----|
| `get_stream_kwargs` | Bridge `forwarded_props` → `user_context`, inject `AppContext` into config |
| `get_schema_keys` | Exclude `AppContext` (HTTP clients) from state snapshots |
| `_handle_single_event` | Filter `TypeError` from raw tool outputs |
| `run_with_context` | Set request-scoped `AppContext`, call `run()` with metadata upsert on completion |

### What We Don't Override

| Method | Why |
|--------|-----|
| `_merge_state` | Default `langgraph_default_merge_state` handles messages, tools, context correctly |
| `run` | Core execution loop is correct; we wrap it in `run_with_context` |

## Related

- [COPILOTKIT_INTEGRATION.md](copilotkit.md) — Full CopilotKit integration guide (tool wiring, `useCopilotReadable`, SSE event mapping)
- [../ARCHITECTURE.md](../architecture/overview.md) — How the graph, agent LLM, and tool executor interact with the AG-UI surface
