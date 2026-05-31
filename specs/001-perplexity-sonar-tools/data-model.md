# Data Model: Perplexity Sonar Tools

**Branch**: `001-perplexity-sonar-tools` | **Date**: 2026-04-14

## Entities

### PerplexityClient

Shared singleton responsible for authenticated communication with the Perplexity API.

| Attribute | Type | Description |
|-----------|------|-------------|
| base_url | string | API base URL (`https://api.perplexity.ai`) |
| api_key | string | Bearer token for authentication |
| http_client | async HTTP client | Connection-pooled client instance |

**Lifecycle**: Created on first tool invocation (lazy init). Lives for process lifetime. Thread-safe via locking.

**Relationships**: Referenced by all 4 Perplexity tool instances.

### PerplexityToolConfig (per tool, in tools.yaml)

| Attribute | Type | Description |
|-----------|------|-------------|
| enabled | boolean | Whether this tool is registered at startup |
| api_key | string | API key (empty = read from env var) |
| model | string | Sonar model ID (`sonar`, `sonar-pro`, etc.) |
| timeout_seconds | integer | Per-tool HTTP timeout |
| max_result_chars | integer | Overall output cap (chars) |
| max_chars_per_chunk | integer | Always 0 (not applicable for synthesized output) |
| display_name | string | Frontend display name |
| description | string | Short description for tooltips |
| prompt_description | string | LLM-facing description for tool selection |
| usage_guidance_for_llm | string | System prompt guidance when tool is enabled |
| usage_guidance_for_fe | object | Frontend toggle guidance (`turn_on`, `leave_off`) |
| example_query | string | Example query shown in UI |
| icon | string | Emoji icon |
| status | string | `active` or `coming_soon` |
| fallback_tools | list[string] | Tool IDs to try on failure |

**Relationships**: One config block per tool. Read by `_load_single_web_tool()` at startup.

### PerplexityRequest (transient, per invocation)

| Attribute | Type | Description |
|-----------|------|-------------|
| model | string | Sonar model ID |
| messages | list[message] | `[{role: "system", content: ...}, {role: "user", content: query}]` |
| max_tokens | integer | Optional output token limit |
| temperature | float | Sampling temperature (default 0.7) |
| web_search_options | object | `{search_context_size: "medium"}` |
| search_recency_filter | string | Optional: `hour`, `day`, `week`, `month` |

**Lifecycle**: Created per tool invocation, discarded after response.

### PerplexityResponse (transient, per invocation)

| Attribute | Type | Description |
|-----------|------|-------------|
| id | string | Unique response ID |
| model | string | Model that generated the response |
| choices | list | `[{message: {content: "answer..."}, finish_reason: "stop"}]` |
| citations | list[string] | Ordered list of source URLs (1-indexed from answer text) |
| search_results | list[object] | Parallel array: `{title, url, date, snippet}` per source |
| usage | object | Token counts: `prompt_tokens`, `completion_tokens`, `total_tokens` |

**Relationships**: `citations` and `search_results` maintain same ordering. Inline markers `[1]`, `[2]` in answer text are 1-indexed into `citations`.

### ToolOutput (formatted string returned to agent)

Format:
```
{answer text with [N] citation markers}

Sources:
[1] {url}
[2] {url}
...
```

**Validation rules**:
- Answer text must be non-empty
- Each `[N]` marker in text must have a corresponding entry in citations
- Output length capped by `max_result_chars` from ToolMetadata

## Entity Relationships

```
PerplexityToolConfig (4 instances in tools.yaml)
    │
    ├── read at startup by loader.py
    │   └── creates ToolMetadata + BaseTool instances
    │       └── registered in ToolRegistry
    │
    └── each tool instance holds reference to:
        └── PerplexityClient (singleton)
            │
            ├── sends PerplexityRequest
            └── receives PerplexityResponse
                └── formatted as ToolOutput (string)
                    └── capped by tool_node.py (max_result_chars)
```

## State Transitions

Tools have two states managed at startup:

```
[Config Loaded] ──enabled=true + key present──► [Registered + Executable]
                ──enabled=true + key missing──► [Registered + Metadata-Only]
                ──enabled=false──────────────► [Not Registered]
```

No runtime state transitions. Configuration changes require restart.
