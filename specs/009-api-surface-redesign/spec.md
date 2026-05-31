# Spec 009: LRA API Surface Enhancements — Glass Box Redesign

**Created:** 2026-04-13
**Last Updated:** 2026-04-14
**Status:** COMPLETE — all 7 tasks (A1-A7) implemented and validated
**Repo:** `langgraph-retrieval-agents`
**Requested by:** Tetiana (FE), documented in `agent-redesign-implementation.md`
**Priority:** HIGH — tasks A1 and A2 block FE launch

---

## Table of Contents

1. [Overview](#1-overview)
2. [A1: Extend Tools Endpoint](#2-a1-extend-tools-endpoint)
3. [A2: Message Feedback Endpoint](#3-a2-message-feedback-endpoint)
4. [A3: Persona Info in ExecutionMeta](#4-a3-persona-info-in-executionmeta)
5. [A4: Per-Conversation Stats Endpoint](#5-a4-per-conversation-stats-endpoint)
6. [A5: Date Range Filtering](#6-a5-date-range-filtering-on-conversations)
7. [A6: Conversation Export Endpoint](#7-a6-conversation-export-endpoint)
8. [A7: Paginated Message Loading](#8-a7-paginated-message-loading)
9. [Dependency Graph](#9-dependency-graph)
10. [File Map](#10-file-map)

---

## 1. Overview

This spec covers 7 API endpoint changes in the LRA (LangGraph Retrieval Agents) FastAPI
service that the Glass Box FE redesign requires. These are "contract changes" — they define
or modify HTTP endpoints the FE consumes. They do NOT create new agent tools (see Spec 010)
or modify the NestJS proxy layer (see Spec 011).

### Priority Order

| # | Task | Effort | Blocks FE Launch | Status |
|---|------|--------|------------------|--------|
| A1 | Extend tools endpoint fields | 2-4 hrs | Yes — Tools page | **DONE** — new fields on ToolMetadata, to_dict(), YAML, loader. Tests pass (115 unit). |
| A2 | Message feedback endpoint | 1-2 days | Yes — thumbs up/down | **DONE** — `POST /api/glass-box/feedback`, TTL cache run_id→span_id, Phoenix annotation. Tests pass (13 unit). |
| A3 | Persona info in ExecutionMeta | 1-2 hrs | No — blocks PersonaBadge | **DONE** — `template_id` + `template_name` on ExecutionMeta, ValidatedUserProps, UserContext, finalize_node. Tests pass (7 unit). |
| A4 | Per-conversation stats endpoint | 4-8 hrs | No — enriches sidebar | **DONE** — `GET /api/internal/conversations/{id}/stats`, pure aggregation from JSONB runs[]. Tests pass (30 unit). |
| A5 | Date range filtering | 2-4 hrs | No — sidebar filtering | **DONE** — `start_date` / `end_date` params + `_is_valid_iso_date` validator. Tests pass (18 unit). |
| A6 | Conversation export endpoint | 4-8 hrs | No — bulk export | **DONE** — `GET /api/internal/conversations/export` (JSON + CSV streaming). New `export.py`. Tests pass (18 unit). |
| A7 | Paginated message loading | 4-8 hrs | No — FE has client-side mitigation | **DONE** — `GET /api/glass-box/threads/{id}/messages` with `limit` + `before` cursor. Tests pass (11 unit). |

### Request Flow Context

All these endpoints are served by the LRA FastAPI service. The FE never calls LRA directly —
requests flow through Glass-Box-BE (NestJS) which proxies to LRA:

```
Glass-Box-FE
    |
    |  HTTP (port 3000)
    v
Glass-Box-BE (NestJS)
    |
    |  HTTP proxy (port 8005)
    v
LRA (FastAPI)
    |
    |  API prefix: /api/glass-box/* or /api/internal/*
    v
  Endpoints defined in this spec
```

**Important:** Glass-Box-BE proxies `/api/agent/tools` → LRA `/api/glass-box/tools`.
New LRA endpoints will need corresponding proxy routes in GBBE (see Spec 011 or
coordinate with BE developer).

---

## 2. A1: Extend Tools Endpoint

**Priority:** HIGH — blocks the FE Tools page switching from hardcoded to API-driven
**Effort:** 2-4 hours

### 2.1 Current State

**Endpoint:** `GET /api/glass-box/tools`
**File:** `src/retrieval_agent/api/routes/tools.py` (line 23)

The endpoint returns tools via `ToolMetadata.to_dict()`:

```python
# Current to_dict() — src/retrieval_agent/tools/registry/models.py lines 106-119
def to_dict(self) -> dict[str, Any]:
    result: dict[str, Any] = {
        "id": self.id,
        "display_name": self.display_name,
        "category": self.category.value,
        "description": self.description,
        "icon": self.icon,
        "requires_api_key": self.requires_api_key,
        "enabled_by_default": self.enabled_by_default,
    }
    if self.long_description:
        result["long_description"] = self.long_description
    return result
```

**FE current state:**
- `toggleableTools.ts` (glass-box-fe) hardcodes 5 tools including `web_map` and `web_research`
  as `comingSoon: true`
- FE `ResearchTool` interface expects: `id`, `display_name`, `category`, `description`,
  optional `icon`, `requires_api_key`, `enabled_by_default`
- FE does NOT use `categories` array from the response

**Critical problems with current tools:**
- `tavily_search` and `tavily_deep` are both `TavilySearch` with different `search_depth`.
  Having two separate toggles forces the USER to choose depth — the LLM should decide this
  adaptively based on query complexity.
- `tavily_deep` is displayed as "Web Crawl" in the FE — but it's actually
  `TavilySearch(search_depth="advanced")`, NOT a crawl. The real Tavily Crawl API
  (`POST /crawl`, `TavilyCrawl`) follows links from a root URL — completely different.

**What exists in YAML but is NOT exposed:**
- `usage_guide` — string field on many tools in `configs/tools.yaml`
- Tool entries for `web_map`, `web_research`, and `tavily_crawl` do NOT exist in YAML

**What does NOT exist anywhere:**
- `example_query` — no YAML field, no model field
- `status` — no tool-level status field (only runtime `ToolOutputMeta.status`)
- `usage_guidance` structured object with `turn_on`/`leave_off`

### 2.2 Tool Restructuring — The 5-Tool Lineup

As part of A1, we merge `tavily_search` and `tavily_deep` into a single `web_search` tool
where the LLM adaptively chooses `search_depth` ("basic" or "advanced") based on query
complexity. We also add the real crawl, map, and research tools.

**Before (3 tools + 2 placeholders — user decides depth):**

| Tool ID | LC class | FE display | Problem |
|---------|----------|------------|---------|
| `tavily_search` | `TavilySearch(basic)` | "Web Search" | User must choose this vs deep |
| `tavily_deep` | `TavilySearch(advanced)` | "Web Crawl" | **Wrong name + user must choose** |
| `tavily_extract` | `TavilyExtract` | "Web Extract" | OK |
| `web_map` | *(none)* | "Web Map" (coming soon) | Placeholder |
| `web_research` | *(none)* | "Web Research" (coming soon) | Placeholder |

**After (5 tools — LLM decides depth, correct naming):**

| Tool ID | LC class | FE display | Tavily API | Status |
|---------|----------|------------|------------|--------|
| `web_search` | `StructuredTool` wrapping `TavilySearch` | "Web Search" | POST /search | **merge** |
| `tavily_extract` | `TavilyExtract` | "Web Extract" | POST /extract | exists |
| `tavily_crawl` | `TavilyCrawl` | "Web Crawl" | POST /crawl | **new** |
| `web_map` | `TavilyMap` | "Web Map" | POST /map | **new** |
| `web_research` | `TavilyResearch` | "Web Research" | POST /research | **new** |

**Key changes:**
1. **Merge:** `tavily_search` + `tavily_deep` → `web_search` (LLM picks `search_depth`)
2. **New tool:** `tavily_crawl` using `TavilyCrawl` — the REAL crawl (follows links)
3. **New tool:** `web_map` using `TavilyMap` — URL discovery (no content)
4. **New tool:** `web_research` using `TavilyResearch` — autonomous deep research

**Design decision:** The `web_search` tool exposes `search_depth` as an LLM parameter.
The LLM adaptively decides basic vs advanced: "What's the weather?" → basic.
"Compare cloud pricing across AWS, Azure, GCP" → advanced. The user just sees one toggle.

### 2.3 Merge Blast Radius: `tavily_search` + `tavily_deep` → `web_search`

See Spec 010 B0 for full implementation details. Summary of files affected:

**LRA files (delete + create + modify):**

| Action | File |
|--------|------|
| DELETE | `src/retrieval_agent/tools/definitions/web_search/tavily_search.py` |
| DELETE | `src/retrieval_agent/tools/definitions/web_search/tavily_deep.py` |
| CREATE | `src/retrieval_agent/tools/definitions/web_search/web_search.py` |
| Modify | `__init__.py` exports, `loader.py`, `tools.yaml`, `config.py`, tests, docs |

**FE files (FE developer must update):**

| File | Change |
|------|--------|
| `src/features/chat/config/toggleableTools.ts` | Remove `tavily_search` + `tavily_deep`. Add `web_search` |
| `src/features/chat/config/toolCategories.ts` | Update keys |
| `src/features/chat/hooks/parseSourcesFromResult.ts` | `web_search` + backward-compat aliases for old tool names |

### 2.4 Required Response Shape

```json
{
  "tools": [
    {
      "id": "web_search",
      "display_name": "Web Search",
      "category": "web_search",
      "description": "Searches the web for current information, adaptively choosing search depth",
      "usage_guidance": {
        "turn_on": "When you want up-to-date information from the web",
        "leave_off": "If you're working only with internal knowledge base documents"
      },
      "example_query": "What were emagine's competitors' latest quarterly results?",
      "icon": "search",
      "enabled_by_default": true,
      "status": "active"
    },
    {
      "id": "tavily_extract",
      "display_name": "Web Extract",
      "category": "web_search",
      "description": "Extracts content from specific URLs",
      "usage_guidance": {
        "turn_on": "When you have a specific URL and want to read its full content",
        "leave_off": "If you don't have a specific URL — use Web Search first"
      },
      "example_query": "Extract the content from https://docs.example.com/pricing",
      "icon": "file-text",
      "enabled_by_default": true,
      "status": "active"
    },
    {
      "id": "tavily_crawl",
      "display_name": "Web Crawl",
      "category": "web_search",
      "description": "Crawls a website from a root URL, following links and extracting content",
      "usage_guidance": {
        "turn_on": "When you want to explore an entire website and extract content from multiple pages",
        "leave_off": "If you only need a single page — use Web Extract instead"
      },
      "example_query": "Crawl the documentation at docs.example.com and extract all pages",
      "icon": "globe",
      "enabled_by_default": false,
      "status": "active"
    },
    {
      "id": "web_map",
      "display_name": "Web Map",
      "category": "web_search",
      "description": "Discovers the page structure of a website (URLs only, no content)",
      "usage_guidance": {
        "turn_on": "When you want to understand the structure of a website",
        "leave_off": "If you already know the specific page you need"
      },
      "example_query": "Map the structure of docs.example.com",
      "icon": "map",
      "enabled_by_default": false,
      "status": "active"
    },
    {
      "id": "web_research",
      "display_name": "Web Research",
      "category": "web_search",
      "description": "Runs an autonomous deep research process and produces a report with citations",
      "usage_guidance": {
        "turn_on": "When a question requires gathering and synthesizing multiple sources",
        "leave_off": "For simple factual lookups or single-source queries"
      },
      "example_query": "Research the current competitive landscape for AI coding assistants",
      "icon": "book-open",
      "enabled_by_default": false,
      "status": "active"
    }
  ],
  "count": 5
}
```

**Changes from current response:**
1. **Merged** `tavily_search` + `tavily_deep` → `web_search` (LLM adaptively picks depth)
2. **Added** `tavily_crawl` — the REAL Tavily Crawl tool (`TavilyCrawl`)
3. **Added** `web_map` and `web_research`
4. Added `usage_guidance` (object with `turn_on`/`leave_off`)
5. Added `example_query` (string)
6. Added `status` (`"active"` | `"coming_soon"`)
7. Dropped `categories` array (FE does not use it)
8. **FE now shows 5 toggles instead of 5 (was 3+2 placeholders, now 5 real)**

### 2.5 Implementation Steps

**Step 1: Update `configs/tools.yaml`**

Add new fields to each existing tool and add placeholder entries:

```yaml
# Under tools.web_search — ALL 5 TOOLS:

web_search:                      # MERGED from tavily_search + tavily_deep
  enabled: true
  display_name: "Web Search"
  description: "Searches the web for current information, adaptively choosing search depth"
  icon: "search"
  api_key: ""
  max_results_basic: 5           # Results when LLM picks search_depth="basic"
  max_results_advanced: 10       # Results when LLM picks search_depth="advanced"
  status: active
  example_query: "What were emagine's competitors' latest quarterly results?"
  usage_guidance_for_llm: >
    Search the web for current information. Choose search_depth parameter:
    'basic' (default) for quick factual lookups (5 results, snippets).
    'advanced' for complex research, comparisons, or when basic was insufficient
    (10 results, full page content). The tool handles depth selection internally.
  usage_guidance_for_fe:
    turn_on: "When you want up-to-date information from the web"
    leave_off: "If you're working only with internal knowledge base documents"

tavily_extract:
  # ... existing fields preserved ...
  example_query: "Extract the content from https://docs.example.com/pricing"
  status: active
  usage_guidance_for_llm: >
    Extract the full text content from one or more web page URLs. Use after
    web_search returned promising URLs, or when user provides a specific URL.
  usage_guidance_for_fe:
    turn_on: "When you have a specific URL and want to read its full content"
    leave_off: "If you don't have a specific URL — use Web Search first"

tavily_crawl:                    # NEW — uses TavilyCrawl (real Tavily Crawl API)
  enabled: true
  display_name: "Web Crawl"
  description: "Crawls a website from a root URL, following links and extracting content"
  icon: "globe"
  api_key: ""
  status: active
  example_query: "Crawl the documentation at docs.example.com and extract all pages"
  usage_guidance_for_llm: >
    Crawl a website starting from a root URL, following links to discover and extract
    content from multiple pages. Use when you need content from an entire section of
    a website, not just one page. For a single page, use tavily_extract. For URL
    discovery without content, use web_map.
  usage_guidance_for_fe:
    turn_on: "When you want to explore an entire website and extract content from multiple pages"
    leave_off: "If you only need a single page — use Web Extract instead"

web_map:                         # NEW — uses TavilyMap (Tavily Map API)
  enabled: true
  display_name: "Web Map"
  description: "Discovers the page structure of a website (URLs only, no content)"
  icon: "map"
  api_key: ""
  status: active
  example_query: "Map the structure of docs.example.com"
  usage_guidance_for_llm: >
    Discover the URL structure of a website. Returns URLs only, no content.
    Use to understand what pages exist before deciding which to extract.
    For content extraction, use tavily_extract or tavily_crawl.
  usage_guidance_for_fe:
    turn_on: "When you want to understand the structure of a website"
    leave_off: "If you already know the specific page you need"

web_research:                    # NEW — uses TavilyResearch (Tavily Research API)
  enabled: true
  display_name: "Web Research"
  description: "Runs an autonomous deep research process and produces a report with citations"
  icon: "book-open"
  api_key: ""
  status: active
  example_query: "Research the current competitive landscape for AI coding assistants"
  usage_guidance_for_llm: >
    Use for complex research questions requiring multi-source synthesis. This tool
    autonomously decomposes the query, searches multiple sources, and produces a
    comprehensive report with citations. Takes 30-120 seconds.
  usage_guidance_for_fe:
    turn_on: "When a question requires gathering and synthesizing multiple sources"
    leave_off: "For simple factual lookups or single-source queries"
```

**Step 2: Update `ToolMetadata` dataclass**

File: `src/retrieval_agent/tools/registry/models.py`

```python
@dataclass
class ToolMetadata:
    # ... existing fields ...
    usage_guidance_for_llm: str = ""       # Replaces usage_guide, used in system prompt
    usage_guidance_for_fe: dict = field(default_factory=dict)  # NEW: {turn_on, leave_off}
    example_query: str = ""                # NEW
    status: str = "active"                 # NEW: "active" | "coming_soon"
```

**Step 3: Update `to_dict()`**

The `to_dict()` method exposes fields to the FE. It should expose `usage_guidance_for_fe`
as `usage_guidance` (the FE-facing key name):

```python
def to_dict(self) -> dict[str, Any]:
    result: dict[str, Any] = {
        "id": self.id,
        "display_name": self.display_name,
        "category": self.category.value,
        "description": self.description,
        "icon": self.icon,
        "requires_api_key": self.requires_api_key,
        "enabled_by_default": self.enabled_by_default,
        "status": self.status,
    }
    # Existing conditional field (already in codebase)
    if self.long_description:
        result["long_description"] = self.long_description
    # New conditional fields
    if self.usage_guidance_for_fe:
        result["usage_guidance"] = self.usage_guidance_for_fe
    if self.example_query:
        result["example_query"] = self.example_query
    return result
```

Note: `requires_api_key` kept for backward compat with FE `ResearchTool` interface.

**Step 4: Update loader**

File: `src/retrieval_agent/tools/registry/loader.py`

In each `_load_*_tools` function, pass new fields when constructing `ToolMetadata`:

```python
ToolMetadata(
    # ... existing fields ...
    usage_guidance_for_llm=getattr(tool_cfg, "usage_guidance_for_llm", ""),
    usage_guidance_for_fe=getattr(tool_cfg, "usage_guidance_for_fe", {}),
    example_query=getattr(tool_cfg, "example_query", ""),
    status=getattr(tool_cfg, "status", "active"),
)
```

For placeholder entries (`web_map`, `web_research`), use `register_metadata_only()` so they
appear in the tools list API but are not executable.

> **Note on `usage_guide` rename:** The current `usage_guide: str` field in `tools.yaml`
> is used in system prompts to instruct the LLM when to use a tool. The FE wants a
> structured object with `turn_on`/`leave_off` keys. Rather than breaking the system prompt
> pipeline, we introduce **two fields**:
>
> - `usage_guidance_for_llm: str` — replaces `usage_guide`, used in the system prompt
>   (internal, not exposed to FE). Existing `usage_guide` values migrate here.
> - `usage_guidance_for_fe: dict` — the structured `{turn_on, leave_off}` object
>   exposed in the tools API response for the FE.
>
> Internally, update all code that reads `usage_guide` to read `usage_guidance_for_llm`
> instead. The YAML rename is a one-time migration of existing `usage_guide` strings.

**Step 5: Update list endpoint response**

File: `src/retrieval_agent/api/routes/tools.py`

Remove `categories` from response:

```python
return {
    "tools": [tool.to_dict() for tool in visible],
    "count": len(visible),
}
```

### 2.6 Testing

- Unit test: `to_dict()` includes new fields when set, omits when empty
- Unit test: placeholder tools with `status: "coming_soon"` appear in listing
- Unit test: `web_map`/`web_research` not executable (metadata-only)
- Integration: `GET /api/glass-box/tools` returns full shape

### 2.7 GBBE Proxy Impact

Glass-Box-BE `AgentProxyService.fetchAgentTools()` (file:
`glass-box-be/src/features/agent-integration/services/agent-proxy.service.ts` lines 274-328)
currently types the response as `{ tools: Array<{id, display_name, category, description, ...}> }`.
The typed client schema needs updating to include the new optional fields, or the proxy must
pass-through untyped. Coordinate with BE developer.

---

## 3. A2: Message Feedback Endpoint

**Priority:** HIGH — required for thumbs up/down on agent responses
**Effort:** 1-2 days

### 3.1 Current State

**What exists:**
- Phoenix annotation API: `add_annotation(span_id, name, label=None, score=None,
  explanation=None, annotator_kind="HUMAN", metadata=None)` in
  `src/retrieval_agent/observability/scoring.py` (line 72)
- `run_id` tracked in copilot.py via `messages_in_process` dict — used for AG-UI message
  deduplication, not for span mapping
- `_upsert_conversation_metadata()` persists per-run analytics in JSONB
  (`copilot.py` lines 830-996)
- OTEL spans are created per-request but `span_id` is NOT persisted per `run_id`

**What does NOT exist:**
- No `run_id -> span_id` mapping
- No feedback endpoint
- No feedback UI in FE (MessageActions.tsx has copy/export/regenerate only)

### 3.2 API Contract

**Endpoint:** `POST /api/glass-box/feedback`

**Request:**

```json
{
  "thread_id": "conv-abc-123",
  "message_id": "msg-xyz-456",
  "run_id": "run-789",
  "feedback_type": "thumbs_up",
  "explanation": "Very helpful response"
}
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `thread_id` | string | Yes | Conversation/thread ID |
| `message_id` | string | Yes | AG-UI message ID |
| `run_id` | string | Yes | AG-UI run ID for this response |
| `feedback_type` | enum | Yes | `"thumbs_up"` or `"thumbs_down"` |
| `explanation` | string | No | Optional free-text explanation |

**Response (200):**

```json
{
  "status": "ok",
  "feedback_id": "fb-uuid-here"
}
```

**Error responses:**
- 404: `run_id` not found in mapping (expired or invalid)
- 422: Validation error (missing required field, invalid feedback_type)

### 3.3 Architecture

```
FE: User clicks thumbs up on a message
  |
  v
GBBE: POST /api/agent/feedback → proxy → LRA POST /api/glass-box/feedback
  |
  v
LRA feedback route:
  1. Look up span_id from run_id via in-memory TTL cache
  2. Call scoring.add_annotation(span_id, "user_feedback", label, score, explanation)
  3. Persist feedback in conversation_metadata JSONB
  4. Return feedback_id
```

### 3.4 Implementation Steps

**Step 1: Capture run_id → span_id mapping in copilot.py**

The OTEL root span for each agent run is created before `graph.ainvoke()`. We need to
capture the `span_id` from the current span context and store it keyed by `run_id`.

File: `src/retrieval_agent/api/routes/copilot.py`

```python
# Module-level TTL cache (use a simple dict with cleanup, or cachetools.TTLCache)
from cachetools import TTLCache
_run_span_cache: TTLCache[str, str] = TTLCache(maxsize=10000, ttl=3600)

# Inside event_generator(), after span context is captured:
span_ctx = capture_span_context()
if span_ctx and run_id:
    _run_span_cache[run_id] = span_ctx.span_id
```

**Step 2: Create feedback route**

File: `src/retrieval_agent/api/routes/feedback.py` (NEW)

```python
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from typing import Literal
import uuid

router = APIRouter(prefix="/glass-box", tags=["feedback"])

class FeedbackRequest(BaseModel):
    thread_id: str
    message_id: str
    run_id: str
    feedback_type: Literal["thumbs_up", "thumbs_down"]
    explanation: str = ""

class FeedbackResponse(BaseModel):
    status: str = "ok"
    feedback_id: str

@router.post("/feedback", response_model=FeedbackResponse)
async def submit_feedback(request: FeedbackRequest) -> FeedbackResponse:
    from .copilot import _run_span_cache

    # 1. Look up span_id
    span_id = _run_span_cache.get(request.run_id)
    if not span_id:
        raise HTTPException(status_code=404, detail="Run ID not found or expired")

    # 2. Annotate in Phoenix
    label = request.feedback_type  # "thumbs_up" or "thumbs_down"
    score = 1.0 if request.feedback_type == "thumbs_up" else 0.0
    from retrieval_agent.observability import add_annotation
    add_annotation(
        span_id=span_id,
        name="user_feedback",
        label=label,
        score=score,
        explanation=request.explanation,
        annotator_kind="HUMAN",
        metadata={
            "thread_id": request.thread_id,
            "message_id": request.message_id,
        },
    )

    # 3. Persist in conversation metadata (optional, for sidebar display)
    feedback_id = str(uuid.uuid4())
    # ... persist to conversation_metadata JSONB ...

    return FeedbackResponse(feedback_id=feedback_id)
```

**Step 3: Register route**

File: `src/retrieval_agent/api/router.py`

```python
from .routes.feedback import router as feedback_router
router.include_router(feedback_router)
```

### 3.5 Design Decisions

**Q: Why in-memory TTL cache instead of database?**
A: Feedback is expected within minutes of a response. A 1-hour TTL with 10K max entries is
sufficient. Database persistence adds complexity without benefit — the `span_id` is only
needed to write the Phoenix annotation, after which the feedback is persisted there.

**Q: What if `run_id` expires before user gives feedback?**
A: Return 404. The FE should handle this gracefully (e.g., "Feedback window expired").
Consider increasing TTL to 24h if users frequently return to give feedback later.

**Q: Should feedback also be stored in conversation_metadata?**
A: Yes, for sidebar/analytics. Add a `feedback` array to the run entry in
`metadata.analytics.runs[]`.

### 3.6 Testing

- Unit test: `submit_feedback` with valid `run_id` calls `add_annotation` with correct args
- Unit test: `submit_feedback` with missing `run_id` returns 404
- Unit test: `run_span_cache` TTL expiry behavior
- Integration: Full flow from copilot stream → cache → feedback submission

### 3.7 GBBE Proxy Impact

GBBE needs a new proxy route: `POST /api/agent/feedback` → LRA `POST /api/glass-box/feedback`.
Add to `AgentController` (glass-box-be) as a simple passthrough.

### 3.8 Dependency: `cachetools`

`cachetools` is a transitive dependency (via other packages) but NOT a direct dependency.
Add it explicitly to `pyproject.toml`:

```bash
uv add cachetools
```

Alternatively, if avoiding new dependencies is preferred, use a simple dict with manual
TTL cleanup (less robust but zero new deps):

```python
import time

_run_span_cache: dict[str, tuple[str, float]] = {}  # {run_id: (span_id, timestamp)}
_CACHE_TTL = 3600  # 1 hour

def _cache_set(run_id: str, span_id: str) -> None:
    _run_span_cache[run_id] = (span_id, time.monotonic())
    # Lazy cleanup: remove expired entries (max 100 per call to bound cost)
    now = time.monotonic()
    expired = [k for k, (_, t) in list(_run_span_cache.items())[:100] if now - t > _CACHE_TTL]
    for k in expired:
        del _run_span_cache[k]
```

**Recommendation:** Use `cachetools.TTLCache` — it's a well-tested, widely-used library
that handles TTL expiry, max-size eviction, and thread-safety correctly.

---

## 4. A3: Persona Info in ExecutionMeta

**Priority:** LOW — blocks FE PersonaBadge component on assistant messages
**Effort:** 1-2 hours

### 4.1 Current State

**`ExecutionMeta` TypedDict** — `src/retrieval_agent/graph/state.py` lines 47-71:
Does NOT include `template_id` or `template_name`.

**`UserContext` TypedDict** — `src/retrieval_agent/graph/state.py` lines 73-85:
DOES include `template_id: str` and `template_prompt: str` (but not `template_name`).

**FE sends** `template_id` + `template_prompt` via `forwardedProps` in
`useAgentSession.ts` lines 270-284. Does NOT send `template_name`.

**`finalize_node`** — `src/retrieval_agent/graph/nodes/finalize.py`:
Computes ExecutionMeta from tokens, latencies, confidence, etc. Does NOT read template fields
from `user_context`.

### 4.2 Required Changes

**Step 1: Add fields to ExecutionMeta**

File: `src/retrieval_agent/graph/state.py`

```python
class ExecutionMeta(TypedDict, total=False):
    # ... existing fields ...
    template_id: str
    template_name: str
```

**Step 2: FE must send `template_name` in forwardedProps (RECOMMENDED)**

The LRA codebase has no template store — it cannot look up a name from an ID. The FE must
include `template_name` alongside `template_id` in `forwardedProps`.

**Why this is the best whole-application approach:**
1. The template store lives in GBBE (not LRA) — LRA has no way to resolve name from ID
2. FE already has the template object loaded when the user selects a persona
3. Adding one field to `forwardedProps` is trivial (1 line FE change)
4. Keeps LRA stateless — receives what it needs without cross-service calls
5. The `template_name` round-trips back to FE in `ExecutionMeta` for the PersonaBadge
6. Captures point-in-time truth — if a template is later renamed/deleted, the stored name
   in `ExecutionMeta` still correctly reflects what persona was active during that response

**Why NOT have FE resolve client-side:** FE would need to join `execution_meta.template_id`
against its template list for every message render, which is fragile (template could be
deleted/renamed after the message was created).

FE change (glass-box-fe `useAgentSession.ts`):

```typescript
if (selectedTemplate) {
    props.template_id = selectedTemplate.id;
    props.template_prompt = selectedTemplate.prompt;
    props.template_name = selectedTemplate.name;  // NEW
}
```

**Step 3: Add to ValidatedUserProps**

File: `src/retrieval_agent/api/routes/copilot.py` (ValidatedUserProps, ~line 109-133):

```python
class ValidatedUserProps(BaseModel):
    # ... existing fields ...
    template_name: str = ""  # NEW
```

**Step 4: Propagate to UserContext**

Ensure `template_name` flows through `get_stream_kwargs` → `user_context` state. Add
`template_name` to the `UserContext` TypedDict in `state.py`:

```python
class UserContext(TypedDict, total=False):
    # ... existing fields ...
    template_name: str
```

**Step 5: Read in finalize_node**

File: `src/retrieval_agent/graph/nodes/finalize.py`

In `finalize_node()` (there is no separate `_compute_execution_meta()` function — the
meta dict is built directly inside `finalize_node`), after the existing meta dict is built:

```python
user_ctx = state.get("user_context", {})
meta["template_id"] = user_ctx.get("template_id", "")
meta["template_name"] = user_ctx.get("template_name", "")
```

### 4.3 Testing

- Unit test: `finalize_node` includes `template_id` and `template_name` in output when present
- Unit test: Defaults to empty strings when not set

### 4.4 Data Flow

```
FE: forwardedProps { template_id, template_prompt, template_name }
  → GBBE proxy → LRA POST /copilot
  → copilot.py: ValidatedUserProps extracts template_name
  → user_context state
  → finalize_node reads from state["user_context"]
  → ExecutionMeta { template_id, template_name }
  → CUSTOM event "execution_meta" → STATE_SNAPSHOT
  → FE: PersonaBadge reads template_name from execution_meta
```

---

## 5. A4: Per-Conversation Stats Endpoint

**Priority:** MEDIUM — enriches sidebar conversation list with analytics
**Effort:** 4-8 hours

### 5.1 Current State

- `_upsert_conversation_metadata()` in copilot.py persists per-run analytics as JSONB in the
  `conversation_metadata` table. Each run entry contains: `tokens`, `latency_ms`, `model`,
  `confidence`, `tools`, `timestamp`, `tool_rounds`.
- `GET /api/internal/analytics` returns aggregate stats across ALL conversations (not per-conv).
- No per-conversation stats endpoint exists.
- FE sidebar shows only `title` and `lastActivityAt` per conversation.

### 5.2 API Contract

**Endpoint:** `GET /api/internal/conversations/{conversation_id}/stats`

**Response (200):**

```json
{
  "conversation_id": "conv-abc-123",
  "message_count": 8,
  "total_runs": 3,
  "total_tokens": 12500,
  "avg_latency_ms": 3200,
  "last_model": "vertex_ai/gemini-2.5-flash",
  "last_confidence": "high",
  "last_run_at": "2026-04-08T10:30:00Z"
}
```

**Error responses:**
- 404: Conversation not found

### 5.3 Implementation

File: `src/retrieval_agent/api/routes/conversations.py`

```python
@router.get("/{conversation_id}/stats")
async def get_conversation_stats(
    conversation_id: str,
    pool: asyncpg.Pool = Depends(get_pool),
) -> dict[str, Any]:
    row = await pool.fetchrow(
        """
        SELECT conversation_id, message_count, metadata
        FROM conversation_metadata
        WHERE conversation_id = $1
        """,
        conversation_id,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Conversation not found")

    metadata = row["metadata"] or {}
    analytics = metadata.get("analytics", {})
    runs = analytics.get("runs", [])

    # NOTE: run_entry field names (from copilot._upsert_conversation_metadata):
    #   total_tokens, total_latency_ms, model_id, model_display_name,
    #   input_tokens, output_tokens, retrieval_latency_ms, generation_latency_ms,
    #   tool_rounds, max_tool_rounds, confidence, confidence_score,
    #   intent_type, intent_label, source_count, had_errors, timestamp
    # There is NO "tools" list on run_entry.

    total_tokens = sum(r.get("total_tokens", 0) for r in runs)
    latencies = [r.get("total_latency_ms", 0) for r in runs if r.get("total_latency_ms")]
    avg_latency = int(sum(latencies) / len(latencies)) if latencies else 0
    last_run = runs[-1] if runs else {}

    return {
        "conversation_id": conversation_id,
        "message_count": row["message_count"],
        "total_runs": len(runs),
        "total_tokens": total_tokens,
        "avg_latency_ms": avg_latency,
        "last_model": last_run.get("model_id", ""),
        "last_confidence": last_run.get("confidence", ""),
        "last_run_at": last_run.get("timestamp", ""),
    }
```

### 5.4 Testing

- Unit test: Stats aggregation logic with sample JSONB data
- Unit test: Empty runs array returns zeroed stats
- Unit test: 404 for non-existent conversation

---

## 6. A5: Date Range Filtering on Conversations — DONE

**Status:** DONE — `start_date` / `end_date` query params on `list_conversations` + `_is_valid_iso_date` validator. 18 unit tests pass.
**Priority:** LOW — enables sidebar time-based conversation filtering
**Effort:** 2-4 hours

### 6.1 Current State

`GET /api/internal/conversations` query params (file: `conversations.py` lines 155-170):
- `user_id` (default `""`)
- `limit` (default 10, 1-100)
- `cursor` (optional ISO timestamp for cursor pagination)
- `query` (optional title search, min 3 chars, ILIKE)

No date range params exist.

### 6.2 Required Changes

Add optional query parameters:

```
GET /api/internal/conversations?user_id=...&start_date=2026-04-01&end_date=2026-04-08
```

File: `src/retrieval_agent/api/routes/conversations.py`

```python
@router.get("")
async def list_conversations(
    # ... existing params ...
    start_date: str | None = Query(None, description="ISO date, inclusive lower bound"),
    end_date: str | None = Query(None, description="ISO date, inclusive upper bound"),
) -> dict[str, Any]:
    # Add to WHERE clause builder:
    if start_date:
        conditions.append("last_activity_at >= %s")
        params.append(start_date)
    if end_date:
        conditions.append("last_activity_at <= %s")
        params.append(end_date + "T23:59:59Z")
```

### 6.3 Testing

- Unit test: Date filtering with start_date only, end_date only, both
- Unit test: Combines correctly with existing cursor and query params
- Edge case: Invalid date format returns 422

---

## 7. A6: Conversation Export Endpoint — DONE

**Status:** DONE — `GET /api/internal/conversations/export` (JSON + CSV streaming downloads). New file `export.py`, registered in router. 18 unit tests pass.
**Priority:** LOW — blocks Settings page "Export chat history" button
**Effort:** 4-8 hours

### 7.1 Current State

- FE exports a single conversation client-side via `exportConversation.ts` (txt, PDF, Word)
  using messages already in memory from `fetchThreadState`
- No bulk export endpoint exists
- Checkpoint messages stored in LangGraph checkpointer (Postgres)

### 7.2 API Contract

**Endpoint:** `GET /api/internal/conversations/export`

**Query params:**

| Param | Type | Required | Description |
|-------|------|----------|-------------|
| `user_id` | string | Yes | Filter by user |
| `format` | enum | No | `"json"` (default) or `"csv"` |
| `start_date` | string | No | ISO date lower bound |
| `end_date` | string | No | ISO date upper bound |

**Response:** Streaming download (Content-Disposition: attachment)

**JSON format:**

```json
[
  {
    "conversation_id": "conv-abc",
    "title": "Billing rates in Germany",
    "created_at": "2026-04-01T10:00:00Z",
    "messages": [
      {"role": "human", "content": "What are Java developer rates?", "timestamp": "..."},
      {"role": "ai", "content": "Based on the data...", "timestamp": "..."}
    ]
  }
]
```

**CSV format:** Flattened rows:

```
conversation_id,title,timestamp,role,content
conv-abc,"Billing rates in Germany",2026-04-01T10:00:00Z,human,"What are Java developer rates?"
conv-abc,"Billing rates in Germany",2026-04-01T10:01:00Z,ai,"Based on the data..."
```

### 7.3 Implementation

File: `src/retrieval_agent/api/routes/export.py` (NEW)

1. Query `conversation_metadata` for user's conversations (with date filter)
2. For each conversation, load checkpoint via `checkpointer.aget_tuple(config)`
3. Extract messages from checkpoint state
4. Format as JSON or CSV
5. Return as `StreamingResponse` with appropriate Content-Type

### 7.4 Design Considerations

- **Pagination:** For users with 1000+ conversations, load in batches of 50
- **Memory:** Stream the response — don't build entire export in memory
- **Rate limiting:** Consider a rate limit or max conversations per export
- **Timeout:** Set a generous timeout (60s+) for large exports

### 7.5 Testing

- Unit test: JSON format output structure
- Unit test: CSV format with proper escaping
- Unit test: Date range filtering
- Integration: Export with real checkpointer data

---

## 8. A7: Paginated Message Loading — DONE

**Status:** DONE — `GET /api/glass-box/threads/{id}/messages` with `limit` and `before` cursor. Server-side slicing of checkpoint messages. 11 unit tests pass.
**Priority:** MEDIUM — current approach loads all messages at once
**Effort:** 4-8 hrs (short-term server-side slicing)

### 8.1 Current State

- `GET /api/glass-box/threads/{thread_id}/state` returns the FULL checkpoint including ALL
  messages (`conversations.py` line 335+)
- FE has client-side chunking: `MESSAGES_PER_CHUNK = 50` with IntersectionObserver
  (`ChatPage.tsx` lines 16-19, 73-129)
- LangGraph checkpointer always loads full state — no native partial message retrieval

### 8.2 API Contract

**Endpoint:** `GET /api/glass-box/threads/{thread_id}/messages`

**Query params:**

| Param | Type | Default | Description |
|-------|------|---------|-------------|
| `limit` | int | 50 | Messages to return (1-100) |
| `before` | string | None | Message ID cursor for backward pagination |

**Response (200):**

```json
{
  "messages": [
    {
      "id": "msg-abc-123",
      "type": "human",
      "content": "What are Java developer rates?",
      "additional_kwargs": {},
      "response_metadata": {}
    },
    {
      "id": "msg-def-456",
      "type": "ai",
      "content": "Based on the data...",
      "additional_kwargs": {},
      "response_metadata": {}
    }
  ],
  "has_more": true,
  "oldest_message_id": "msg-abc-123"
}
```

### 8.3 Implementation Options

**Option A: Server-side slicing (short-term, recommended)**

Load full checkpoint server-side, slice the messages array, return requested window.
Saves network bandwidth and FE memory. Server still loads everything but this is acceptable
for conversations under ~500 messages.

```python
@threads_router.get("/{thread_id}/messages")
async def get_messages(
    thread_id: str,
    limit: int = Query(50, ge=1, le=100),
    before: str | None = Query(None),
) -> dict[str, Any]:
    config = create_thread_config(thread_id)
    snapshot = await checkpointer.aget_tuple(config)
    if not snapshot:
        raise HTTPException(404, "Thread not found")

    messages = snapshot.values.get("messages", [])

    # Find cursor position
    if before:
        idx = next((i for i, m in enumerate(messages) if m.id == before), len(messages))
        messages = messages[:idx]

    # Take last `limit` messages (most recent)
    sliced = messages[-limit:]
    has_more = len(messages) > limit

    return {
        "messages": [msg_to_dict(m) for m in sliced],
        "has_more": has_more,
        "oldest_message_id": sliced[0].id if sliced else None,
    }
```

**Option B: Dedicated message table (long-term)**

Materialize messages to a separate table on each graph run. Enables true database-level
pagination. Higher effort (schema, migration, dual-write logic) but scales to 10K+ messages.

### 8.4 Endpoint Responsibilities (3 endpoints, clear separation)

```
GET /threads/{id}/state      → Full thread state (AG-UI restore + FE single-conv export)
GET /threads/{id}/messages   → Paginated messages (chat message list UI)
GET /conversations/export    → Bulk data dump, JSON/CSV (Settings "Export all history")
```

The existing `/threads/{id}/state` endpoint stays UNCHANGED — AG-UI needs full state for
thread restoration.

### 8.5 Testing

- Unit test: Pagination returns correct slice
- Unit test: `before` cursor finds correct position
- Unit test: `has_more` flag is correct
- Unit test: Empty thread returns empty array

---

## 9. Dependency Graph

```mermaid
graph TD
    A1["A1: Extend tools endpoint"] -->|"blocks"| FE_Tools["FE: Tools page API-driven"]
    A2["A2: Feedback endpoint"] -->|"blocks"| FE_Feedback["FE: Thumbs up/down UI"]
    A3["A3: Persona in ExecutionMeta"] -->|"blocks"| FE_Badge["FE: PersonaBadge"]
    A4["A4: Conv stats"] -->|"enriches"| FE_Sidebar["FE: Sidebar stats"]
    A5["A5: Date filtering"] -->|"enriches"| FE_DateFilter["FE: Sidebar date filter"]
    A6["A6: Export"] -->|"blocks"| FE_Export["FE: Bulk export"]
    A7["A7: Paginated messages"] -->|"improves"| FE_Perf["FE: Chat performance"]
    A1 -->|"prerequisite for"| Spec010["Spec 010: web_map / web_research tools"]
    A5 -->|"reuses logic"| A6
```

---

## 10. File Map

All paths relative to `langgraph-retrieval-agents/`.

| Task | Action | File |
|------|--------|------|
| A1 | Modify | `configs/tools.yaml` — add fields, placeholder entries |
| A1 | Modify | `src/retrieval_agent/tools/registry/models.py` — extend `ToolMetadata`, `to_dict()` |
| A1 | Modify | `src/retrieval_agent/tools/registry/loader.py` — pass new fields |
| A1 | Modify | `src/retrieval_agent/api/routes/tools.py` — update response shape |
| A2 | Create | `src/retrieval_agent/api/routes/feedback.py` — feedback endpoint |
| A2 | Modify | `src/retrieval_agent/api/routes/copilot.py` — run_id→span_id cache |
| A2 | Modify | `src/retrieval_agent/api/router.py` — register feedback_router |
| A3 | Modify | `src/retrieval_agent/graph/state.py` — add to ExecutionMeta, UserContext |
| A3 | Modify | `src/retrieval_agent/graph/nodes/finalize.py` — read template fields |
| A3 | Modify | `src/retrieval_agent/api/routes/copilot.py` — ValidatedUserProps |
| A4 | Modify | `src/retrieval_agent/api/routes/conversations.py` — add stats endpoint |
| A5 | Modify | `src/retrieval_agent/api/routes/conversations.py` — add date params |
| A6 | Create | `src/retrieval_agent/api/routes/export.py` — export endpoint |
| A6 | Modify | `src/retrieval_agent/api/router.py` — register export_router |
| A7 | Modify | `src/retrieval_agent/api/routes/conversations.py` — paginated messages |
