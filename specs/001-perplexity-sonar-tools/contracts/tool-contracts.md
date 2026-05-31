# Tool Contracts: Perplexity Sonar Tools

**Branch**: `001-perplexity-sonar-tools` | **Date**: 2026-04-14

## Overview

Four tools registered in the tool registry under `ToolCategory.WEB_SEARCH`. All follow the existing `_load_single_web_tool()` registration pattern and share a single `PerplexityClient` instance.

---

## Tool 1: `perplexity_search`

**Purpose**: Fast factual web search with cited sources
**Model**: `sonar`
**Timeout**: 10s

### Input Schema

```json
{
  "type": "object",
  "properties": {
    "query": {
      "type": "string",
      "description": "The search query for finding current web information"
    }
  },
  "required": ["query"]
}
```

### Output Format

```text
{Concise answer with inline [1], [2] citation markers}

Sources:
[1] https://example.com/source-1
[2] https://example.com/source-2
```

### Metadata

| Field | Value |
|-------|-------|
| display_name | Perplexity Search |
| category | WEB_SEARCH |
| icon | search emoji |
| max_result_chars | 12000 |
| max_chars_per_chunk | 0 |
| requires_api_key | true |
| fallback_tools | `["web_search"]` |

### Error Cases

| Condition | Behavior |
|-----------|----------|
| No API key | Factory returns None; tool registered as metadata-only |
| Invalid API key (401) | Returns error string: "Authentication failed..." |
| Rate limited (429) | Returns error string: "Rate limited..." |
| Timeout (>10s) | Returns error string: "Request timed out..." |
| Service error (5xx) | Returns error string: "Service unavailable..." |
| Zero results | Returns answer with empty sources list |

---

## Tool 2: `perplexity_ask`

**Purpose**: Comprehensive Q&A with detailed, structured answers
**Model**: `sonar-pro`
**Timeout**: 30s

### Input Schema

```json
{
  "type": "object",
  "properties": {
    "query": {
      "type": "string",
      "description": "The question to answer comprehensively with web-sourced information"
    }
  },
  "required": ["query"]
}
```

### Output Format

Same as `perplexity_search` — answer text with citation markers and sources list.

### Metadata

| Field | Value |
|-------|-------|
| display_name | Perplexity Ask |
| category | WEB_SEARCH |
| icon | chat emoji |
| max_result_chars | 15000 |
| max_chars_per_chunk | 0 |
| requires_api_key | true |
| fallback_tools | `["perplexity_search", "web_search"]` |

### Error Cases

Same error handling pattern as `perplexity_search`.

---

## Tool 3: `perplexity_research`

**Purpose**: Deep multi-source research producing comprehensive reports
**Model**: `sonar-deep-research`
**Timeout**: 120s

### Input Schema

```json
{
  "type": "object",
  "properties": {
    "query": {
      "type": "string",
      "description": "The research topic requiring in-depth, multi-source investigation and synthesis"
    }
  },
  "required": ["query"]
}
```

### Output Format

Same structure as other tools but significantly longer answer with more citations. May include `<think>...</think>` reasoning blocks from the model (stripped before output).

### Metadata

| Field | Value |
|-------|-------|
| display_name | Perplexity Research |
| category | WEB_SEARCH |
| icon | research emoji |
| max_result_chars | 30000 |
| max_chars_per_chunk | 0 |
| requires_api_key | true |
| fallback_tools | `["perplexity_ask", "web_search"]` |

### Error Cases

| Condition | Behavior |
|-----------|----------|
| Same as other tools | Same patterns |
| Timeout (>120s) | Returns error string: "Deep research timed out after 120s..." |

### Special Considerations

- This tool has significantly lower rate limits than other Perplexity tools (5-100 RPM depending on tier)
- Responses may contain `<think>` blocks with internal reasoning — strip these before returning to agent
- Most expensive Perplexity tool — independent toggle is critical

---

## Tool 4: `perplexity_reason`

**Purpose**: Step-by-step reasoning combined with web evidence
**Model**: `sonar-reasoning-pro`
**Timeout**: 30s

### Input Schema

```json
{
  "type": "object",
  "properties": {
    "query": {
      "type": "string",
      "description": "The analytical question requiring logical reasoning with supporting web evidence"
    }
  },
  "required": ["query"]
}
```

### Output Format

Same structure as other tools. May include `<think>...</think>` reasoning blocks (stripped before output).

### Metadata

| Field | Value |
|-------|-------|
| display_name | Perplexity Reason |
| category | WEB_SEARCH |
| icon | reasoning emoji |
| max_result_chars | 15000 |
| max_chars_per_chunk | 0 |
| requires_api_key | true |
| fallback_tools | `["perplexity_ask", "web_search"]` |

### Error Cases

Same error handling pattern as `perplexity_search`.

---

## Shared Contract: PerplexityClient

### Constructor

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| api_key | string | yes | Perplexity API Bearer token |
| base_url | string | no | Default: `https://api.perplexity.ai` |
| max_connections | int | no | Default: 20 |
| keepalive_expiry | int | no | Default: 30 (seconds) |

### Method: `complete()`

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| model | string | yes | Sonar model ID |
| query | string | yes | User query |
| system_prompt | string | no | System instruction (default: "Be precise and concise.") |
| timeout | float | no | Per-request timeout in seconds |
| search_context_size | string | no | `low`, `medium`, `high` (default: `medium`) |

**Returns**: `dict` with keys:
- `answer`: string — the response text (with `<think>` blocks stripped)
- `citations`: list[string] — source URLs in order
- `search_results`: list[dict] — `{title, url, date, snippet}` per source
- `usage`: dict — token counts

**Raises**: Returns error string (not exception) on failure — consistent with existing tool error handling.

### Singleton Access

```
get_perplexity_client(api_key: str) -> PerplexityClient
```

Thread-safe, lazy-initialized. Returns same instance for same API key across all tool invocations.

---

## Configuration Contract (tools.yaml)

```yaml
tools:
  web_search:
    # Tier 1: enabled by default — agent selects autonomously
    perplexity_search:
      enabled: true
      enabled_by_default: true       # Tier 1 — ON in frontend by default
      api_key: ""  # from PERPLEXITY_API_KEY env var
      model: "sonar"
      timeout_seconds: 10
      max_result_chars: 12000
      max_chars_per_chunk: 0
      display_name: "Perplexity Search"
      description: "Fast web search with cited sources via Perplexity AI"
      prompt_description: "..."
      usage_guidance_for_llm: "PREFERRED web search tool. Use for factual queries..."
      fallback_tools: ["web_search"]
      # ... (icon, status, example_query, usage_guidance_for_fe)

    perplexity_ask:
      enabled: true
      enabled_by_default: true       # Tier 1 — ON in frontend by default
      # ... (same structure, model: sonar-pro, timeout: 30)

    # Tier 2: visible but disabled by default — user must opt in
    perplexity_research:
      enabled: true
      enabled_by_default: false      # Tier 2 — OFF by default (slow, expensive)
      # ... (same structure, model: sonar-deep-research, timeout: 120)

    perplexity_reason:
      enabled: true
      enabled_by_default: false      # Tier 2 — OFF by default (specialized)
      # ... (same structure, model: sonar-reasoning-pro, timeout: 30)

    # Tavily: visible as fallback, disabled by default
    web_search:
      enabled: true
      enabled_by_default: false      # Fallback — user toggles ON if preferred
      # ... (existing config, prompt_description updated to "Alternative web search")
```

Each tool config block follows the existing `SingleToolConfig(extra="allow")` pattern — no config model changes needed. The `enabled_by_default` field maps to `ToolMetadata.enabled_by_default` which controls the initial toggle state in the frontend.
