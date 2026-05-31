# CopilotKit / AG-UI Protocol Integration

This document describes how to integrate the Retrieval Agent with CopilotKit frontends using the AG-UI protocol.

## Overview

The Retrieval Agent exposes an AG-UI protocol compatible endpoint at `/copilot`. This enables seamless integration with:

- **CopilotKit React Components** - AI-powered chat interfaces (`useCopilotChat`, `CopilotChat`, etc.)
- **CopilotKit Runtime** - Backend orchestration layer (Next.js API route, NestJS, or standalone)
- **Any AG-UI compatible client** - The protocol is an open standard

## Quick Reference

### Get Available Tools

```bash
curl "http://localhost:${AGENT_PORT:-8001}/copilot/tools"
```

Returns tool definitions in AG-UI format that consumers can use directly.

### Minimal Request (No Tools)

```json
{
  "thread_id": "conv-123",
  "run_id": "run-456",
  "messages": [{"id": "m1", "role": "user", "content": "Hello!"}],
  "tools": [],
  "context": [],
  "state": {},
  "forwarded_props": {}
}
```

### Request with Tools (Native AG-UI)

```json
{
  "thread_id": "conv-123",
  "run_id": "run-789",
  "messages": [{"id": "m2", "role": "user", "content": "Tell me about billing"}],
  "tools": [
    {"name": "weaviate", "description": "Search internal docs", "parameters": {}},
    {"name": "neo4j", "description": "Graph search", "parameters": {}},
    {"name": "tavily_search", "description": "Web search", "parameters": {}}
  ],
  "context": [
    {"description": "Current page", "value": "Billing Dashboard"}
  ],
  "state": {},
  "forwarded_props": {
    "user_id": "user-123"
  }
}
```

## Design Decisions

### 1. LangGraphHttpAgent (not HttpAgent)

The Python backend uses `ag-ui-langgraph` which emits LangGraph-style events. CopilotKit Runtime must use `LangGraphHttpAgent` (from `@copilotkit/runtime/langgraph`) to understand this format. The generic `HttpAgent` is for non-LangGraph AG-UI backends.

### 2. Strict Mode Tool Enablement

**Important:** The agent operates in "strict mode" by default - it will ONLY use tools that are explicitly enabled. If no tools are provided, the agent responds using LLM knowledge alone.

This design:
- Gives frontends full control over which tools are available
- Prevents unexpected tool usage (security/billing control)
- Allows per-request tool customization

### 3. Tool Enablement (Native AG-UI)

Tools are passed via the native AG-UI `tools` array. The backend reads from `state["tools"]`.

```json
{
  "tools": [
    {"name": "weaviate", "description": "Search internal docs", "parameters": {}},
    {"name": "neo4j", "description": "Graph search", "parameters": {}}
  ]
}
```

CopilotKit frontends populate this array by registering `useCopilotAction` with `available: "remote"` for each tool. Direct AG-UI clients pass the array explicitly.

Backend reads enabled tools from: `state["tools"]`

### 4. Context Passing (Application Context Only)

The `context` array is for **application context** (page info, user filters, etc.) — NOT for tool enablement.

```json
{
  "context": [
    {"description": "Current page", "value": "Billing Dashboard"}
  ]
}
```

CopilotKit frontends use `useCopilotReadable()` to populate this array. Direct AG-UI clients pass it explicitly.

Backend reads context from: `state["ag-ui"]["context"]`

**Important:** Do NOT use `context` for tool enablement — use the `tools` array instead.

### 5. User Context via forwarded_props

User identity — passed via `properties` prop in CopilotKit, received as `forwarded_props`:

```json
{
  "forwarded_props": {
    "user_id": "user-123",
    "department": "legal",
    "role": "analyst"
  }
}
```

- `user_id` → personal_rag `X-User-ID` header (required for user-scoped retrieval)
- `department` → KB access routing
- `role` → access control

These are bridged to `state["user_context"]` in `get_stream_kwargs()` and read by `tool_node_fn()` via ContextVars.

**Document scoping** (document IDs for `personal_rag`) is handled via AG-UI `context`, not `forwarded_props`. The wire shape is a JSON object `{"scoped_to_documents": ["doc-id-1", ...]}` attached as a `ContextItem` with `description="personal_rag_scope"`, parsed in `src/retrieval_agent/api/routes/copilot.py`.

### 4. Turn-Based Context Management

The backend tracks conversation "turns" (each user message = new turn) and manages:
- **accumulated_results**: Results from tool executions, reset each turn
- **tools_called_history**: Which tools were called, reset each turn
- **turn_tools_summary**: Summary of tools used in previous turns (for LLM context)

This prevents context overload while maintaining conversation continuity.

### 5. Custom Event for Sources

Retrieved sources are emitted as AG-UI `CUSTOM` events (`sources_updated`) from the
tool execution path (tool node/finalize path), not a dedicated fuse node. Frontends can
capture these via `useCoAgentStateRender` hook to display sources in real-time.

### 6. Parallel Tool Execution

The agent planner can select multiple tools to run in parallel when beneficial (for
example, querying multiple retrieval tools in one round).

## Architecture

```mermaid
flowchart TB
    subgraph Frontend["React Frontend (CopilotKit Components)"]
        Hooks["useCopilotChat or prebuilt UI"]
        Runtime["CopilotKit Runtime (Node.js)"]
        Hooks --> Runtime
    end

    subgraph Backend["Python FastAPI Backend"]
        Copilot["/copilot — AG-UI endpoint (ag-ui-langgraph)"]
    end

    Runtime -->|AG-UI Protocol over SSE| Copilot

    style Frontend fill:#eff6ff,stroke:#2563eb,color:#1e3a5f
    style Backend fill:#fff7ed,stroke:#ea580c,color:#7c2d12
```

Component detail:

| Layer | Element | Role |
|---|---|---|
| Frontend | `useCopilotChat()` or `CopilotChat` / `CopilotSidebar` / `CopilotPopup` | Headless hook or prebuilt chat UI |
| Frontend | CopilotKit Runtime | Next.js API route (dev) or NestJS service (prod); uses `copilotKitEndpoint()` |
| Backend | `/copilot` endpoint | Receives `RunAgentInput`, runs the LangGraph workflow, streams AG-UI events |

### Key Components

1. **CopilotKit React Components** (`@copilotkit/react-core`, `@copilotkit/react-ui`)
   - Provides hooks like `useCopilotChat()` for headless integration
   - Prebuilt UI components like `CopilotChat`, `CopilotSidebar`, `CopilotPopup`
   - Handles message state, streaming, and tool call rendering

2. **CopilotKit Runtime** (`@copilotkit/runtime`)
   - Runs in Node.js (Next.js API route or NestJS service)
   - Uses `copilotKitEndpoint()` to connect to remote AG-UI agents
   - Translates between CopilotKit protocol and AG-UI protocol

3. **Python Backend** (`ag-ui-langgraph`, FastAPI)
   - Implements AG-UI compatible endpoint using `LangGraphAgent`
   - Streams events: `RUN_STARTED`, `TEXT_MESSAGE_*`, `TOOL_CALL_*`, etc.
   - Full LangGraph workflow with orchestration, tools, and generation

## Endpoints

### `GET /copilot/tools`

Get available tool definitions in AG-UI format. Consumers should call this to populate the `tools` array.

**Response:**

```json
{
  "tools": [
    {
      "name": "weaviate",
      "description": "Semantic/hybrid search over internal documents...",
      "parameters": {"type": "object", "properties": {}},
      "category": "retrieval"
    },
    {
      "name": "neo4j",
      "description": "Knowledge graph search for entity relationships...",
      "parameters": {"type": "object", "properties": {}},
      "category": "retrieval"
    }
  ],
  "count": 10
}
```

### `POST /copilot`

Main AG-UI endpoint for agent invocation. Uses the native `ag-ui-langgraph` package for automatic event translation.

**Request Format (RunAgentInput):**

```json
{
  "thread_id": "conversation-123",
  "run_id": "run-456",
  "messages": [
    {
      "id": "msg-1",
      "role": "user",
      "content": "What is our billing policy?"
    }
  ],
  "tools": [
    {
      "name": "weaviate_search",
      "description": "Search knowledge base using vector similarity",
      "parameters": {"type": "object", "properties": {}}
    },
    {
      "name": "neo4j_search",
      "description": "Search knowledge graph for relationships",
      "parameters": {"type": "object", "properties": {}}
    },
    {
      "name": "tavily_search",
      "description": "Search the web for current information",
      "parameters": {"type": "object", "properties": {}}
    }
  ],
  "context": [
    {"description": "Current document", "value": "Billing Policy Document v2.1"}
  ],
  "state": {},
  "forwarded_props": {}
}
```

**Response:**

Server-Sent Events (SSE) stream with AG-UI protocol events.

### `GET /copilot/health`

Health check for the copilot endpoint.

**Response:**

```json
{
  "status": "ok",
  "agent": {
    "name": "retrieval-agent"
  }
}
```

## Request Fields

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `thread_id` | string | Yes | Unique conversation identifier for maintaining history |
| `run_id` | string | Yes | Unique identifier for this specific invocation |
| `messages` | array | Yes | Full conversation history in AG-UI format |
| `tools` | array | No | **AG-UI tool definitions - determines which tools are available** |
| `context` | array | No | Additional context objects passed to the agent |
| `state` | object | Yes | State object (can be empty `{}`) |
| `forwarded_props` | object | No | User context only (`user_id`, `department`, `role`) |

## Enabling Tools

### Native AG-UI Format

Enable specific tools by passing them in the `tools` array using AG-UI format:

```json
{
  "tools": [
    {"name": "weaviate", "description": "Search internal docs", "parameters": {}},
    {"name": "neo4j", "description": "Graph search", "parameters": {}},
    {"name": "tavily_search", "description": "Web search", "parameters": {}},
    {"name": "date_time", "description": "Current date/time", "parameters": {}}
  ]
}
```

**Get tool definitions from the `/copilot/tools` endpoint** to avoid hardcoding.

### Available Tools

| Tool ID | Category | Description |
|---------|----------|-------------|
| `weaviate` | Retrieval | Semantic/hybrid search over internal documents using Weaviate vector DB |
| `neo4j` | Retrieval | Knowledge graph search for entity relationships using Neo4j |
| `tavily_search` | Web | Quick web search for current information (Tavily API) |
| `tavily_deep` | Web | Thorough web research with comprehensive results (Tavily API) |
| `tavily_extract` | Web | Extract and parse content from specific URLs |
| `date_time` | Utility | Get current date, time, timezone information |
| `summarize` | Utility | Summarize or condense retrieved content |
| `extract_entities` | Utility | Extract named entities (people, orgs, locations) from text |
| `extract_keywords` | Utility | Extract key terms and phrases from content |
| `compare` | Utility | Compare and contrast multiple pieces of information |

### Tool Enablement Behavior

| `tools` Array | Behavior |
|---------------|----------|
| `[]` (empty array) | No tools used - direct LLM response |
| `[{name: "weaviate"}, {name: "neo4j"}]` | Only these tools available to agent |
| Not provided | Same as empty - no tools used (strict mode) |

## forwarded_props Reference

The `forwarded_props` object is used for **user context only** (not tool enablement):

```json
{
  "forwarded_props": {
    "user_id": "user-123",
    "department": "sales",
    "role": "analyst"
  }
}
```

| Field | Type | Description |
|-------|------|-------------|
| `user_id` | string | User identifier for personal_rag `X-User-ID` and logging |
| `department` | string | User department for KB routing |
| `role` | string | User role for access control |

**Note:** Tool enablement is done via the native `tools` array, not `forwarded_props`.

## Using Context Effectively

The `context` array provides application-level information to the agent. This context is used in two places:

1. **Agent Planner** - Helps the LLM understand the user's current state for better tool selection
2. **Generation** - Provides additional context for generating more relevant, focused answers

### Context Format

```json
{
  "context": [
    {"description": "Current page", "value": "Billing Dashboard"},
    {"description": "Selected document", "value": "Billing Policy v2.1"},
    {"description": "User filter", "value": "Last 30 days"}
  ]
}
```

### Effective Context Examples

| Use Case | Description | Value |
|----------|-------------|-------|
| Page awareness | "Current page" | "Billing Dashboard" |
| Document focus | "Selected document" | "Billing Policy v2.1" |
| Text selection | "Selected text" | "The refund policy states..." |
| User filters | "Active filter" | "Department: Sales" |
| Time range | "Date range" | "Jan 1 - Jan 31, 2026" |

### How Context Affects Agent Behavior

1. **Tool Selection**: If context includes "Current page: Billing Dashboard", the agent planner may prioritize billing-related queries
2. **Answer Focus**: Generated answers reference the context (e.g., "Based on your selected document...")
3. **Relevance**: Tools may use context to filter or prioritize results

## Using State Effectively

The `state` object allows pre-populating graph state fields before execution:

```json
{
  "state": {
    "retrieval_sources": ["weaviate"],
    "data_source_ids": ["billing-docs", "policy-docs"]
  }
}
```

### State vs Context

| Field | Purpose | When to Use |
|-------|---------|-------------|
| `context` | Application information for LLM prompts | Page, document, selection, filters |
| `state` | Graph state pre-population | Control retrieval sources, data sources |

### State Fields That Can Be Pre-Populated

| Field | Type | Description |
|-------|------|-------------|
| `retrieval_sources` | `["weaviate", "neo4j"]` | Which retrieval backends to query |
| `data_source_ids` | `string[]` | Specific data source IDs to query |

**Note**: Most use cases should prefer `context` for application information and `tools` for tool enablement. Use `state` only when you need to control internal graph behavior.

## AG-UI Event Types

The endpoint streams the following AG-UI events:

### Lifecycle Events

- `RUN_STARTED` - Agent execution started
- `RUN_FINISHED` - Agent execution completed
- `RUN_ERROR` - Error occurred during execution

### Step Events

- `STEP_STARTED` - Graph node started (e.g., agent, tools, reflect)
- `STEP_FINISHED` - Graph node completed

### Message Events

- `TEXT_MESSAGE_START` - Start of a text message
- `TEXT_MESSAGE_CONTENT` - Text content delta (streaming)
- `TEXT_MESSAGE_END` - End of text message

### Tool Events

- `TOOL_CALL_START` - Tool invocation started
- `TOOL_CALL_ARGS` - Tool arguments
- `TOOL_CALL_END` - Tool invocation completed
- `TOOL_CALL_RESULT` - Tool result

### State Events

- `STATE_SNAPSHOT` - Full state snapshot (see below for structure)
- `MESSAGES_SNAPSHOT` - Conversation messages snapshot

### Custom Events

- `CUSTOM` - Custom events (e.g., `sources_updated` with retrieved sources)

## STATE_SNAPSHOT Structure

The `STATE_SNAPSHOT` event contains the current graph state. Frontends can subscribe to these events to render live state (e.g. CopilotKit's `useCoAgentStateRender` hook or custom SSE consumers).

### Key State Fields

The exact shape can evolve, but these fields are stable and should be treated as primary:

| Field | Type | Description |
|-------|------|-------------|
| `query` | string | Current user query |
| `messages` | array | Conversation messages (includes tool/system checkpoints) |
| `tools` | array | AG-UI enabled tool definitions for the run |
| `user_context` | object | User identity/routing context (`user_id`, `department`, `role`) |
| `ag_ui` | object | AG-UI context namespace |
| `tool_rounds` | number | Productive tool rounds used in this turn |
| `errors` | array | Accumulated non-fatal errors |
| `execution_meta` | object | Final metadata (latency, confidence, retrieval counters) |

For source rendering, prefer `CUSTOM` events (for live updates) and the final API response
metadata over relying on deprecated fields like `fused_results`.

## Example: JavaScript Client

```javascript
// First, fetch available tools
async function getTools() {
  const response = await fetch(`http://localhost:${process.env.AGENT_PORT ?? '8001'}/copilot/tools`);
  const data = await response.json();
  return data.tools;
}

// Stream agent with native AG-UI format
async function* streamAgent(threadId, message, tools = [], context = []) {
  const response = await fetch(`http://localhost:${process.env.AGENT_PORT ?? '8001'}/copilot/`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'Accept': 'text/event-stream',
    },
    body: JSON.stringify({
      thread_id: threadId,
      run_id: crypto.randomUUID(),
      messages: [{
        id: crypto.randomUUID(),
        role: 'user',
        content: message,
      }],
      tools: tools,      // Native AG-UI: [{name, description, parameters}]
      context: context,  // Native AG-UI: [{description, value}]
      state: {},
      forwarded_props: {
        user_id: 'user-123',  // User context only
      },
    }),
  });

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;

    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split('\n');
    buffer = lines.pop() || '';

    for (const line of lines) {
      if (line.startsWith('data: ')) {
        const event = JSON.parse(line.slice(6));
        yield event;
      }
    }
  }
}

// Usage
const allTools = await getTools();
const selectedTools = allTools.filter(t => ['weaviate', 'neo4j'].includes(t.name));
const context = [{ description: 'Current page', value: 'Billing Dashboard' }];

for await (const event of streamAgent('conv-123', 'What is billing?', selectedTools, context)) {
  switch (event.type) {
    case 'TEXT_MESSAGE_CONTENT':
      process.stdout.write(event.delta);
      break;
    case 'RUN_FINISHED':
      console.log('\n[Done]');
      break;
  }
}
```

## Example: Python Client

```python
import httpx
import json
import os
import uuid

async def get_tools() -> list[dict]:
    """Fetch available tool definitions."""
    async with httpx.AsyncClient() as client:
        response = await client.get(
            f"http://localhost:{os.getenv('AGENT_PORT', '8001')}/copilot/tools"
        )
        return response.json()["tools"]

async def stream_agent(
    thread_id: str,
    message: str,
    tools: list[dict] = None,
    context: list[dict] = None,
):
    """Stream agent with native AG-UI format."""
    async with httpx.AsyncClient() as client:
        async with client.stream(
            "POST",
            f"http://localhost:{os.getenv('AGENT_PORT', '8001')}/copilot/",
            json={
                "thread_id": thread_id,
                "run_id": str(uuid.uuid4()),
                "messages": [{
                    "id": str(uuid.uuid4()),
                    "role": "user",
                    "content": message,
                }],
                "tools": tools or [],      # Native AG-UI format
                "context": context or [],  # Native AG-UI format
                "state": {},
                "forwarded_props": {
                    "user_id": "user-123",  # User context only
                },
            },
            headers={"Accept": "text/event-stream"},
        ) as response:
            async for line in response.aiter_lines():
                if line.startswith("data: "):
                    event = json.loads(line[6:])
                    yield event

# Usage
all_tools = await get_tools()
selected = [t for t in all_tools if t["name"] in ["weaviate", "neo4j"]]
context = [{"description": "Current page", "value": "Billing Dashboard"}]

async for event in stream_agent("conv-123", "What is billing?", selected, context):
    if event["type"] == "TEXT_MESSAGE_CONTENT":
        print(event["delta"], end="")
```

## Conversation History

### Message Format

Messages must follow the AG-UI format:

```json
{
  "messages": [
    {"id": "msg-1", "role": "user", "content": "Hello!"},
    {"id": "msg-2", "role": "assistant", "content": "Hello! How can I help?"},
    {"id": "msg-3", "role": "user", "content": "Tell me about billing"}
  ]
}
```

### Client Responsibility

The **client is responsible** for:
1. Sending the full conversation history with each request
2. Including both user and assistant messages
3. Using a consistent `thread_id` for the same conversation

The backend uses checkpointing (`thread_id`) to maintain state between requests, but the client should still send the full message history for reliability. Conversation history can also be retrieved server-side via `GET /api/internal/conversations/{id}` and `GET /api/glass-box/threads/{id}/state` (LangGraph-native thread snapshot). See [`../../src/retrieval_agent/api/routes/conversations.py`](../../src/retrieval_agent/api/routes/conversations.py).

### Multi-Turn Best Practices

1. **Use consistent `thread_id`**: Same thread_id = same conversation
2. **Include all messages**: Send full history, not just the latest message
3. **Generate unique `run_id`**: Each request needs a unique run_id
4. **Generate unique message `id`**: Each message needs a unique id

### Example Multi-Turn Flow

```javascript
// Turn 1
await sendRequest({
  thread_id: "conv-123",
  run_id: "run-1",
  messages: [
    { id: "m1", role: "user", content: "What billing plans exist?" }
  ],
  tools: [
    { name: "weaviate", description: "Search docs", parameters: {} },
    { name: "neo4j", description: "Graph search", parameters: {} }
  ],
  state: {},
  forwarded_props: { user_id: "user-123" }
});

// Turn 2 (include previous messages)
await sendRequest({
  thread_id: "conv-123",  // Same thread
  run_id: "run-2",        // New run ID
  messages: [
    { id: "m1", role: "user", content: "What billing plans exist?" },
    { id: "m2", role: "assistant", content: "There are Standard and Premium plans..." },
    { id: "m3", role: "user", content: "Tell me more about Premium" }
  ],
  tools: [
    { name: "weaviate", description: "Search docs", parameters: {} },
    { name: "neo4j", description: "Graph search", parameters: {} }
  ],
  state: {},
  forwarded_props: { user_id: "user-123" }
});
```

## Configuration

The copilot endpoint is configured in `configs/settings.yaml`:

```yaml
copilotkit:
  # Enable/disable the AG-UI endpoint
  enabled: true
  # Mount path for the endpoint
  endpoint_path: "/copilot"

# Context management settings
generation:
  # Tool history turns to include (cheap - tool names only)
  max_tool_history_turns: 10
  # Tool results turns to include (expensive - full content)
  max_tool_results_turns: 1
  # Message history turns for context
  generate_max_turns: 5
```

## Testing with cURL

```bash
# Health check
curl "http://localhost:${AGENT_PORT:-8001}/copilot/health"

# Get available tools
curl "http://localhost:${AGENT_PORT:-8001}/copilot/tools" | jq

# Simple query (no tools)
curl -X POST "http://localhost:${AGENT_PORT:-8001}/copilot/" \
  -H "Content-Type: application/json" \
  -H "Accept: text/event-stream" \
  -d '{
    "thread_id": "test-123",
    "run_id": "run-456",
    "messages": [{"id": "m1", "role": "user", "content": "Hello"}],
    "tools": [],
    "context": [],
    "state": {},
    "forwarded_props": {}
  }'

# Query with tools (native AG-UI)
curl -X POST "http://localhost:${AGENT_PORT:-8001}/copilot/" \
  -H "Content-Type: application/json" \
  -H "Accept: text/event-stream" \
  -d '{
    "thread_id": "test-123",
    "run_id": "run-789",
    "messages": [{"id": "m2", "role": "user", "content": "Tell me about billing"}],
    "tools": [
      {"name": "weaviate", "description": "Search docs", "parameters": {}},
      {"name": "neo4j", "description": "Graph search", "parameters": {}}
    ],
    "context": [
      {"description": "Current page", "value": "Billing Dashboard"}
    ],
    "state": {},
    "forwarded_props": {"user_id": "test-user"}
  }'
```

## Troubleshooting

### No response or timeout

1. Check the agent is running: `curl "http://localhost:${AGENT_PORT:-8001}/copilot/health"`
2. Verify copilotkit is enabled in settings
3. Check logs for errors

### Tools not executing

1. Ensure tools are passed in the native `tools` array (not `forwarded_props`)
2. Use `/copilot/tools` endpoint to get correct tool definitions
3. Verify tool names match available tools (case-sensitive)
4. Check tool-specific API keys are configured (e.g., `TAVILY_API_KEY`)

### Conversation history not working

1. Use the same `thread_id` across requests
2. Ensure the checkpointer backend is configured correctly
3. For production, use `postgres` backend for persistence

## Related Documentation

- [AG-UI Protocol Specification](https://docs.ag-ui.com)
- [CopilotKit Documentation](https://docs.copilotkit.ai)
- [../ARCHITECTURE.md](../architecture/overview.md) — Agent architecture overview
- [./AG_UI_BEST_PRACTICES.md](ag-ui.md) — AG-UI wire-level protocol reference
