# AG-UI Contract -- `tool_call_progress`

**Owner:** retrieval-agent
**Consumers:** glass-box-fe (progress indicator renderer)
**Status:** active
**Last updated:** 2026-04-23

---

## Overview

Long-running Perplexity tools (`perplexity_research`, `perplexity_reason`)
now emit **real-time progress events** via the AG-UI `CUSTOM` event type
during tool execution. These events carry intermediate reasoning steps
from the Perplexity Sonar API (search thoughts, keywords being searched)
so the frontend can show the user what the tool is doing instead of a
silent spinner.

Events appear **between** `TOOL_CALL_START` and `TOOL_CALL_END` in the
SSE stream. They are best-effort -- the tool works correctly even if no
progress events are emitted (e.g. Perplexity API doesn't support concise
mode for a given model, or the callback silently fails).

**Prerequisites for intermediate reasoning events (as of 2026-04-23):**

All tools now use the `/v1/sonar` endpoint with `search_type: "pro"`
(Pro Search), which enables multi-step reasoning with intermediate
`chat.reasoning` events. Both endpoint and search type are configurable
per-tool in `configs/tools.yaml`.

| Model | `chat.reasoning` (intermediate) | `chat.reasoning.done` |
|---|---|---|
| `sonar` + Pro Search | Yes (thoughts + search keywords) | 1 (with search_results count) |
| `sonar-pro` + Pro Search | Yes (thoughts + search keywords) | 1 (with search_results count) |
| `sonar-reasoning-pro` + Pro Search | Yes (thoughts + search keywords) | 1 (with search_results count) |
| `sonar-deep-research` + Pro Search | Yes (multi-step research) | 1 |

Intermediate events carry real-time search progress:
- `thought`: human-readable status (e.g. "Comparing EU and US AI regulatory approaches...")
- `search_keywords`: queries being executed (e.g. `["EU AI Act status 2026", "US AI regulation 2026"]`)

The client also emits a final progress event from `chat.reasoning.done`:
"Found N sources, generating answer..." as a fallback for any model where
intermediate events don't fire.

---

## Wire format

### SSE event

```
event: CUSTOM
data: {"type":"CUSTOM","name":"tool_call_progress","value":{"tool_name":"perplexity_research","thought":"Searching the web for Java contractor rates Netherlands...","search_keywords":["Java contractor hourly rate Netherlands 2025"]}}
```

### Event schema

```ts
interface ToolCallProgressEvent {
  type: "CUSTOM";
  name: "tool_call_progress";
  value: {
    tool_name: string;        // e.g. "perplexity_research", "perplexity_reason"
    thought: string;          // Human-readable status from Perplexity reasoning
    search_keywords: string[]; // Search queries being executed (may be empty)
  };
}
```

### Contract

| Property | Value |
|---|---|
| Event type | `CUSTOM` |
| Event name | `"tool_call_progress"` |
| Frequency | 0..N events per tool execution (depends on Perplexity API) |
| Ordering | Appears after `TOOL_CALL_START`, before `TOOL_CALL_END` |
| Guaranteed | No -- events are best-effort; FE must handle zero events gracefully |
| `thought` | Free-text string; may be empty |
| `search_keywords` | Array of strings; may be empty |

---

## Example SSE stream

```
event: CUSTOM
data: {"type":"CUSTOM","name":"tool_call_start","value":{"tool_call_id":"abc123","tool_call_name":"perplexity_research"}}

event: CUSTOM
data: {"type":"CUSTOM","name":"tool_call_args","value":{"tool_call_id":"abc123","delta":"{\"query\":\"Java contractor rate in NL\"}"}}

event: CUSTOM
data: {"type":"CUSTOM","name":"tool_call_progress","value":{"tool_name":"perplexity_research","thought":"Searching the web for Java contractor rates Netherlands...","search_keywords":["Java contractor hourly rate Netherlands 2025"]}}

event: CUSTOM
data: {"type":"CUSTOM","name":"tool_call_progress","value":{"tool_name":"perplexity_research","thought":"Searching for freelance developer market rates in Europe...","search_keywords":["freelance developer market rates Europe 2025"]}}

event: CUSTOM
data: {"type":"CUSTOM","name":"tool_call_progress","value":{"tool_name":"perplexity_research","thought":"Analyzing rate trends across sources...","search_keywords":[]}}

event: CUSTOM
data: {"type":"CUSTOM","name":"tool_call_end","value":{"tool_call_id":"abc123"}}

event: CUSTOM
data: {"type":"CUSTOM","name":"tool_call_result","value":{"tool_call_id":"abc123","result":"According to...","latency_ms":47320,...}}
```

---

## Which tools emit progress

| Tool | `stream_progress` | Why |
|---|---|---|
| `perplexity_research` | `true` | Up to 5 minutes; users need feedback |
| `perplexity_reason` | `true` | Up to 45 seconds; reasoning steps are informative |
| `perplexity_search` | `false` | Under 10 seconds; overhead not justified |
| `perplexity_ask` | `false` | Under 30 seconds; single search pass |

Controlled by `stream_progress: true` in `configs/tools.yaml` per tool.

---

## FE integration checklist

- [ ] Listen for `CUSTOM` events with `name === "tool_call_progress"`
- [ ] Display `value.thought` as a status line below the tool execution indicator
- [ ] Optionally display `value.search_keywords` as tags/chips showing active searches
- [ ] When `value.thought` is empty but `search_keywords` is populated, show keywords only
- [ ] Clear the progress indicator on `TOOL_CALL_END`
- [ ] Handle zero progress events gracefully (keep existing spinner behavior)

### XSS note

`thought` and `search_keywords` contain Perplexity-generated strings --
treat as untrusted. Render as plain text, never as raw HTML.

---

## Agent-side configuration

| Key | Default | Effect |
|---|---|---|
| `tools.web_search.perplexity_research.stream_progress` | `true` | Enable/disable progress events for deep research |
| `tools.web_search.perplexity_reason.stream_progress` | `true` | Enable/disable progress events for reasoning |

Override via env: `TOOLS__WEB_SEARCH__PERPLEXITY_RESEARCH__STREAM_PROGRESS=false`
