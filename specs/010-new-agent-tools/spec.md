# Spec 010: LRA New Agent Tools — Glass Box Redesign

**Created:** 2026-04-13
**Last Updated:** 2026-04-14
**Status:** COMPLETE — all tasks (B0-B4) implemented and validated
**Repo:** `langgraph-retrieval-agents`
**Requested by:** Tetiana (FE), documented in `agent-redesign-implementation.md`
**Priority:** MEDIUM — placeholder entries exist in tools API, tool implementations needed

---

## Table of Contents

1. [Overview](#1-overview)
2. [B0: Merge tavily_search + tavily_deep into Unified web_search](#2-b0-merge-tavily_search--tavily_deep-into-unified-web_search)
3. [B1: tavily_crawl — Real Tavily Crawl Tool](#3-b1-tavily_crawl--real-tavily-crawl-tool)
4. [B2: web_map — Tavily Map Tool](#4-b2-web_map--tavily-map-tool)
5. [B3: web_research — Tavily Research Tool](#5-b3-web_research--tavily-research-tool)
6. [B4: Clarification / Disambiguation Tool](#6-b4-clarification--disambiguation-tool)
7. [Shared Infrastructure](#7-shared-infrastructure)
8. [Dependency Graph](#8-dependency-graph)
9. [File Map](#9-file-map)

---

## 1. Overview

This spec covers **1 tool merge + 3 new Tavily tools + 1 utility tool** for the LRA agent.

### The Problem: Two Redundant Search Tools + Mislabeled "Web Crawl"

**Problem 1 — Redundant search tools:** `tavily_search` and `tavily_deep` are both
`TavilySearch` with different `search_depth` parameters. Having two separate toggles forces
the USER to decide between "basic" and "advanced" search — that's a decision the LLM should
make adaptively based on query complexity. "What's the capital of France?" → basic.
"Compare cloud pricing models across AWS, Azure, GCP with recent changes" → advanced.
The agent should figure this out itself, not ask the user.

**Problem 2 — Wrong display name:** `tavily_deep` is displayed as "Web Crawl" in the FE,
but it's actually `TavilySearch(search_depth="advanced")` — a deep search, NOT a crawl.
The real Tavily Crawl API (`POST /crawl`, `TavilyCrawl`) follows links from a root URL
and extracts content from each page — fundamentally different behavior.

### The Solution: Merge + 3 New Tools = 5-Tool Suite

Merge both search tools into a single `web_search` tool where the LLM adaptively chooses
`search_depth` ("basic" or "advanced") based on query complexity. Then add the real crawl,
map, and research tools as separate entries. All use `langchain-tavily` (`>=0.2.17`,
already installed). All share `TAVILY_API_KEY`. **Zero new dependencies.**

**Before (3 tools + 2 placeholders = user decides depth):**

| Tool ID | FE display | Problem |
|---------|------------|---------|
| `tavily_search` | "Web Search" | User must choose this vs deep |
| `tavily_deep` | "Web Crawl" | Wrong name, user must choose this vs basic |
| `tavily_extract` | "Web Extract" | OK |
| `web_map` | "Web Map" (coming soon) | Placeholder |
| `web_research` | "Web Research" (coming soon) | Placeholder |

**After (5 real tools = LLM decides depth):**

| Tool ID | LC class | FE display | Tavily API | Status |
|---------|----------|------------|------------|--------|
| `web_search` | `StructuredTool` wrapping `TavilySearch` | "Web Search" | POST /search | **merge** |
| `tavily_extract` | `TavilyExtract` | "Web Extract" | POST /extract | exists |
| `tavily_crawl` | `TavilyCrawl` | "Web Crawl" | POST /crawl | **new** |
| `web_map` | `TavilyMap` | "Web Map" | POST /map | **new** |
| `web_research` | `TavilyResearch` | "Web Research" | POST /research | **new** |

**Key design decision:** The `web_search` tool exposes `search_depth` as an LLM-choosable
parameter. The LLM adaptively decides "basic" vs "advanced" based on the query:
- Simple factual question → `search_depth="basic"` (5 results, snippets, fast)
- Complex research question → `search_depth="advanced"` (10 results, full content, thorough)
The user sees one "Web Search" toggle. The agent is smarter, not the user.

### Priority Order

| # | Task | Effort | Blocks | Status |
|---|------|--------|--------|--------|
| B0 | Merge `tavily_search` + `tavily_deep` → `web_search` | 4-6 hrs | — | **DONE** — `web_search.py` with StructuredTool, LLM-adaptive `search_depth`, YAML, loader, config. Tests pass. |
| B1 | New `tavily_crawl` (TavilyCrawl) | 4-8 hrs | FE "Web Crawl" toggle | **DONE** — `tavily_crawl.py` wrapping `TavilyCrawl`. Tests pass. |
| B2 | New `web_map` (TavilyMap) | 4-8 hrs | FE toggle | **DONE** — `web_map.py` wrapping `TavilyMap`. Tests pass. |
| B3 | New `web_research` (TavilyResearch) | 1-2 days | FE toggle | **DONE** — `web_research.py` wrapping `TavilyResearch`. Tests pass. |
| B4 | New `request_clarification` | 2-3 days | FE clarification UI | **DONE** — `RequestClarificationTool` in `utility/request_clarification.py`, registered in loader + YAML. Tests pass (17 unit). |

### Prerequisites

- **B0 can be done independently** — no blocking dependencies
- Spec 009 A1 (extend tools endpoint) should be done in parallel or before, to add the new
  fields (`status`, `usage_guidance`, `example_query`) that all tools need

### Tool Architecture in This Codebase

All tools follow this pattern:

```
configs/tools.yaml          ← Tool configuration (display name, description, etc.)
  ↓
tools/registry/loader.py    ← Reads YAML, constructs ToolMetadata, registers tool
  ↓
tools/registry/registry.py  ← Central ToolRegistry singleton
  ↓
tools/definitions/<cat>/    ← BaseTool subclass with _arun() implementation
  ↓
graph/nodes/agent.py        ← Agent binds tools from registry
  ↓
LLM decides to call tool    → AG-UI tool_call event → FE shows spinner
  ↓
Tool executes               → AG-UI tool_result event → FE shows result
```

---

## 2. B0: Merge `tavily_search` + `tavily_deep` into Unified `web_search`

**Priority:** HIGH — cleans up FE, enables smarter agent behavior
**Effort:** 4-6 hours

### 2.1 Why Merge Instead of Rename

Originally we planned to rename `tavily_deep` → `tavily_deep_search`. But both tools are
the same Tavily Search API with different `search_depth` parameters. Having two toggles
forces the USER to decide search depth — that's a decision the LLM should make adaptively.

**The LLM is better at this than the user because:**
- It understands query complexity: "What's GDP of France?" → basic. "Compare EU regulatory
  frameworks for AI across member states" → advanced.
- It can escalate mid-conversation: if basic search returns insufficient results, the LLM
  can retry with advanced depth on the next tool call.
- Users don't understand the difference between "basic" and "advanced" search — they
  just want good results.

### 2.2 What Changes

| Aspect | Before | After |
|--------|--------|-------|
| FE toggles | 2 ("Web Search" + "Web Crawl") | **1 ("Web Search")** |
| Tool IDs | `tavily_search` + `tavily_deep` | **`web_search`** |
| Who decides depth | User (picks a toggle) | **LLM (picks a parameter)** |
| Files | `tavily_search.py` + `tavily_deep.py` | **`web_search.py`** (new) |
| YAML config | 2 sections | **1 section** |
| Display name | "Web Search" + "Web Crawl" (wrong) | **"Web Search"** |

### 2.3 Implementation

File: `src/retrieval_agent/tools/definitions/web_search/web_search.py` (NEW)

The key constraint is that `include_raw_content` is a **constructor-only** parameter on
`TavilySearch` — it cannot be overridden at invoke time. So we create two internal instances
and route between them based on the LLM's `search_depth` choice.

```python
"""Unified web search tool — LLM adaptively chooses search depth."""

import os
from typing import Literal

import structlog
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

logger = structlog.get_logger()


class WebSearchInput(BaseModel):
    query: str = Field(description="The search query")
    search_depth: Literal["basic", "advanced"] = Field(
        default="basic",
        description=(
            "Search depth. Use 'basic' (default) for quick factual lookups — "
            "returns up to 5 results with snippets. Use 'advanced' for complex "
            "research questions, multi-faceted topics, or when you need full "
            "page content from more sources — returns up to 10 results with "
            "raw content. Choose 'advanced' when: comparing multiple entities, "
            "analyzing trends, investigating a topic in depth, or when a previous "
            "basic search returned insufficient information."
        ),
    )


def create_web_search_tool(api_key: str | None = None) -> BaseTool | None:
    """Create unified web search tool with LLM-controlled search depth.

    Internally creates two TavilySearch instances (basic + advanced) and routes
    based on the LLM's search_depth parameter choice.
    """
    key = api_key or os.environ.get("TAVILY_API_KEY")
    if not key:
        logger.info("tavily_tool_disabled", tool="web_search", reason="TAVILY_API_KEY not set")
        return None

    try:
        from langchain_tavily import TavilySearch

        from ....core.config import get_tools_config

        cfg = get_tools_config().web_search.web_search

        basic = TavilySearch(
            tavily_api_key=key,
            max_results=getattr(cfg, "max_results_basic", 5),
            search_depth="basic",
            include_answer=True,
            include_raw_content=False,
        )

        advanced = TavilySearch(
            tavily_api_key=key,
            max_results=getattr(cfg, "max_results_advanced", 10),
            search_depth="advanced",
            include_answer=True,
            include_raw_content=True,
        )

        async def _search(query: str, search_depth: str = "basic") -> str:
            engine = advanced if search_depth == "advanced" else basic
            logger.info(
                "web_search_invoked",
                depth=search_depth,
                query=query[:80],
            )
            result = await engine.ainvoke({"query": query})
            return str(result)

        return StructuredTool.from_function(
            coroutine=_search,
            name="web_search",
            description=(
                "Search the web for current, real-time information. Adaptively choose "
                "search depth: 'basic' for quick factual lookups (5 results, snippets), "
                "'advanced' for complex research needing thorough coverage (10 results, "
                "full page content). Use 'basic' by default. Escalate to 'advanced' when "
                "the question is complex, multi-faceted, involves comparisons, or when "
                "you need detailed source material."
            ),
            args_schema=WebSearchInput,
        )
    except ImportError:
        logger.warning("langchain_tavily_not_installed")
        return None
    except Exception as e:
        logger.error("web_search_tool_creation_failed", error=str(e))
        return None
```

**How the LLM uses it — examples of adaptive behavior:**

```
User: "What's the weather in London?"
LLM → web_search(query="weather London", search_depth="basic")

User: "Compare cloud pricing models across AWS, Azure, and GCP"
LLM → web_search(query="cloud pricing comparison AWS Azure GCP 2026", search_depth="advanced")

User: "Tell me about React 20 features"
LLM → web_search(query="React 20 new features", search_depth="basic")
# If results are thin:
LLM → web_search(query="React 20 detailed feature list changelog", search_depth="advanced")
```

### 2.4 Configuration

Replace `tavily_search` and `tavily_deep` sections in `configs/tools.yaml` with one:

```yaml
web_search:
  web_search:                    # REPLACES tavily_search + tavily_deep
    enabled: true
    display_name: "Web Search"
    description: "Searches the web for current information, adaptively choosing search depth"
    icon: "search"
    api_key: ""
    max_results_basic: 5         # Results for search_depth="basic"
    max_results_advanced: 10     # Results for search_depth="advanced"
    status: active
    example_query: "What were emagine's competitors' latest quarterly results?"
    usage_guidance_for_llm: >
      Search the web for current information. The tool adaptively chooses search
      depth based on the search_depth parameter: use 'basic' for quick factual
      lookups and 'advanced' for complex research needing thorough coverage.
    usage_guidance_for_fe:
      turn_on: "When you want up-to-date information from the web"
      leave_off: "If you're working only with internal knowledge base documents"
```

### 2.5 Files to Delete, Create, and Modify

**Delete:**

| File | Why |
|------|-----|
| `src/retrieval_agent/tools/definitions/web_search/tavily_search.py` | Replaced by `web_search.py` |
| `src/retrieval_agent/tools/definitions/web_search/tavily_deep.py` | Replaced by `web_search.py` |

**Create:**

| File | What |
|------|------|
| `src/retrieval_agent/tools/definitions/web_search/web_search.py` | Unified search tool (code above) |

**Modify (LRA source):**

| File | Change |
|------|--------|
| `src/retrieval_agent/tools/definitions/web_search/__init__.py` | Remove `create_tavily_search_tool`, `create_tavily_deep_tool`. Add `create_web_search_tool` |
| `src/retrieval_agent/tools/definitions/__init__.py` | Update re-exports: remove `create_tavily_search_tool`, `create_tavily_deep_tool`, add `create_web_search_tool` |
| `src/retrieval_agent/tools/registry/loader.py` | Remove `tavily_search` and `tavily_deep` loading blocks. Add `web_search` loading block |
| `configs/tools.yaml` | Remove `tavily_search` + `tavily_deep` sections. Add `web_search` section |
| `src/retrieval_agent/core/config.py` | **CRITICAL:** `WebSearchToolsConfig` has explicit `tavily_search` and `tavily_deep` fields. Must remove both, add `web_search: SingleToolConfig`. Also add fields for new tools: `tavily_crawl`, `web_map`, `web_research` |
| `src/retrieval_agent/context/history_formatter.py` | Update tool name references (docstring examples mention `tavily_deep`) |
| `src/retrieval_agent/context/README.md` | Update documentation |

**Config model change detail (`config.py`):**

The current `WebSearchToolsConfig` at line ~271 is:
```python
class WebSearchToolsConfig(BaseModel):
    tavily_search: SingleToolConfig = Field(default_factory=SingleToolConfig)
    tavily_deep: SingleToolConfig = Field(default_factory=SingleToolConfig)
    tavily_extract: SingleToolConfig = Field(default_factory=SingleToolConfig)
```

Must become:
```python
class WebSearchToolsConfig(BaseModel):
    web_search: SingleToolConfig = Field(default_factory=SingleToolConfig)
    tavily_extract: SingleToolConfig = Field(default_factory=SingleToolConfig)
    tavily_crawl: SingleToolConfig = Field(default_factory=SingleToolConfig)
    web_map: SingleToolConfig = Field(default_factory=SingleToolConfig)
    web_research: SingleToolConfig = Field(default_factory=SingleToolConfig)
```

Note: `SingleToolConfig` uses `model_config = ConfigDict(extra="allow")` so YAML fields
like `max_results_basic`, `max_results_advanced` are accepted without explicit model fields.

**Loader pattern note:** The existing factories (`tavily_search.py`, `tavily_deep.py`) read
their own config via `get_tools_config().web_search.tavily_search` internally. The new
`web_search.py` factory follows the same pattern: `get_tools_config().web_search.web_search`.
The loader passes `api_key` only — all other config is read by the factory.

**Modify (LRA tests):**

| File | Change |
|------|--------|
| `tests/unit/test_tool_registry.py` | Replace `tavily_search`/`tavily_deep` with `web_search` |
| `tests/unit/test_tool_loader.py` | Update |
| `tests/unit/test_tool_definitions.py` | Update |
| `tests/integration/test_live_agui.py` | Update |
| `tests/integration/test_context_integration.py` | Update |
| `tests/unit/test_context.py` | Update |

**Modify (docs):**

| File | Change |
|------|--------|
| `docs/architecture/overview.md` | Update tool references |
| `docs/best-practices/copilotkit.md` | Update |

### 2.6 FE Changes Required (for FE developer)

| File | Change |
|------|--------|
| `src/features/chat/config/toggleableTools.ts` | Remove `tavily_search` and `tavily_deep` entries. Add single `web_search` entry. Remove `comingSoon` from `web_map`, `web_research` entries. Add `tavily_crawl` entry |
| `src/features/chat/config/toolCategories.ts` | Remove `tavily_search`, `tavily_deep` keys from `TOOL_NAME_TO_CATEGORY`. Add `web_search`, `tavily_crawl`, `web_map`, `web_research` → `web_search` |
| `src/features/chat/hooks/parseSourcesFromResult.ts` | Update `WEB_SEARCH_TOOL_NAMES` set: add `web_search`, `tavily_crawl`, `web_map`, `web_research`. Keep `tavily_search` + `tavily_deep` as backward-compat aliases for old conversations |
| `src/features/chat/hooks/useResearchTools.ts` | Verify filtering logic works with new IDs (imports `TOGGLEABLE_TOOLS`) |
| Glass-box-BE `dtos/conversation.dto.ts` | Update Swagger example: `{ web_search: true }` instead of `{ tavily_search: true, tavily_deep: false }` |

### 2.7 Migration / Backward Compatibility

**Active conversations may reference `tavily_search` or `tavily_deep` in checkpoint state.**

This is safe because:
- Tool names in checkpoints appear in `ToolMessage.name` — used for display/source parsing
- The agent binds tools fresh each request from the registry
- Old checkpoint messages with `name="tavily_search"` or `name="tavily_deep"` will still
  render correctly if the FE source parser includes them as aliases

**FE migration path:**
```typescript
// parseSourcesFromResult.ts — keep old names as aliases temporarily
const WEB_SEARCH_TOOL_NAMES = new Set([
    'web_search',           // new unified tool
    'tavily_search',        // backward compat (old conversations)
    'tavily_deep',          // backward compat (old conversations)
]);
```

### 2.8 Testing

- Unit test: `create_web_search_tool()` returns `StructuredTool` with `name="web_search"`
- Unit test: Tool accepts `search_depth` parameter ("basic" | "advanced")
- Unit test: `search_depth="basic"` routes to basic engine (5 results, no raw content)
- Unit test: `search_depth="advanced"` routes to advanced engine (10 results, raw content)
- Unit test: Default `search_depth` is "basic" when LLM doesn't specify
- Unit test: Registration and metadata
- Integration test: Tool registry contains `web_search`, does NOT contain `tavily_search` or `tavily_deep`
- Integration test: `GET /api/glass-box/tools` includes `web_search` only (not two search tools)

---

## 3. B1: `tavily_crawl` — Real Tavily Crawl Tool

**Priority:** MEDIUM
**Effort:** 4-8 hours
**Prerequisite:** B0 (merge) should be done first so "Web Crawl" is no longer confused with
  the old `tavily_deep` tool, but B1 can technically proceed independently.

### 3.1 Purpose

The `tavily_crawl` tool crawls a website starting from a root URL, follows links, and
extracts content from each discovered page. This uses the real Tavily Crawl API — it
follows links like a spider, unlike `web_search` (which runs a search query), and unlike
`tavily_extract` (which only processes explicit URLs you provide).

**How each extraction tool differs:**

| Tool | Input | Follows links? | Extracts content? | Use case |
|------|-------|---------------|-------------------|----------|
| `tavily_extract` | List of known URLs | No | Yes | Read specific pages you already know |
| `tavily_crawl` | One root URL | **Yes** | **Yes** | Explore a site section you haven't mapped |
| `web_map` | One root URL | Yes | No (URLs only) | Discover site structure before extracting |

### 3.2 Implementation

File: `src/retrieval_agent/tools/definitions/web_search/tavily_crawl.py` (NEW)

```python
"""Tavily crawl tool — crawls a website from a root URL, extracting content from pages."""

import os

import structlog
from langchain_core.tools import BaseTool

logger = structlog.get_logger()


def create_tavily_crawl_tool(api_key: str | None = None) -> BaseTool | None:
    """Create Tavily crawl tool using the Tavily Crawl API.

    Crawls a website starting from a root URL, follows links, and extracts
    content from each discovered page. Unlike tavily_extract (which requires
    known URLs), this tool discovers pages by following links.
    """
    key = api_key or os.environ.get("TAVILY_API_KEY")
    if not key:
        logger.info("tavily_tool_disabled", tool="tavily_crawl", reason="TAVILY_API_KEY not set")
        return None

    try:
        from langchain_tavily import TavilyCrawl

        return TavilyCrawl(
            tavily_api_key=key,
            name="tavily_crawl",
            description=(
                "Crawl a website starting from a root URL. Follows links to discover "
                "and extract content from multiple pages. WHEN TO USE: when you need "
                "content from an entire website section — e.g., all documentation pages, "
                "all blog posts, all product pages. For a single known URL, use "
                "tavily_extract. For URL discovery without content, use web_map."
            ),
        )
    except ImportError:
        logger.warning("langchain_tavily_not_installed")
        return None
    except Exception as e:
        logger.error("tavily_crawl_tool_creation_failed", error=str(e))
        return None
```

### 3.3 TavilyCrawl Parameters (for reference)

The `TavilyCrawl.invoke()` method accepts:

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `url` | str | required | Root URL to start crawling |
| `instructions` | str | None | Natural language guidance |
| `max_depth` | int | 1 | How deep to follow links (1-5) |
| `max_breadth` | int | 20 | Links per page |
| `limit` | int | 50 | Total pages to crawl |
| `select_paths` | list[str] | None | Regex patterns to include |
| `exclude_paths` | list[str] | None | Regex patterns to exclude |
| `allow_external` | bool | True | Follow external domain links |
| `extract_depth` | str | "basic" | "basic" or "advanced" |
| `format` | str | "markdown" | "markdown" or "text" |
| `include_images` | bool | False | Include image URLs |

### 3.4 Configuration

```yaml
# configs/tools.yaml under web_search:
tavily_crawl:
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
    a website. For a single page, use tavily_extract. For URL discovery only, use web_map.
  usage_guidance_for_fe:
    turn_on: "When you want to explore an entire website and extract content from multiple pages"
    leave_off: "If you only need a single page — use Web Extract instead"
```

### 3.5 Testing

- Unit test: `create_tavily_crawl_tool()` returns `BaseTool` when API key set, `None` otherwise
- Unit test: Tool name is `"tavily_crawl"`, NOT `"web_crawl"` or `"web_search"`
- Unit test: Registration and metadata
- Integration test: `GET /api/glass-box/tools` includes `tavily_crawl`

---

## 4. B2: `web_map` — Tavily Map Tool

**Priority:** MEDIUM
**Effort:** 4-8 hours
**FE impact:** When `status` changes from `"coming_soon"` to `"active"`, the toggle becomes
  functional in the FE Tools panel

### 4.1 Purpose

The web map tool discovers the page structure of a website — a sitemap of URLs — without
extracting content. It answers "what pages exist on this site?"

**Use cases:**
- "Map the structure of docs.example.com" — understand what documentation exists
- "What pages does emagine.com have?" — competitive analysis
- "Show me the sitemap for our partner portal" — navigation aid

**How all 5 Tavily tools differ:**

| Tool | Tavily API | Input | Follows links? | Content? |
|------|-----------|-------|---------------|----------|
| `web_search` | POST /search | Query string | N/A | Snippets or full (LLM chooses) |
| `tavily_extract` | POST /extract | Known URL(s) | No | Yes |
| `tavily_crawl` | POST /crawl | Root URL | **Yes** | **Yes** |
| **`web_map`** | **POST /map** | **Root URL** | **Yes** | **No (URLs only)** |
| `web_research` | POST /research | Query string | Autonomous | Report |

> **Note:** After B0 merges `tavily_search` + `tavily_deep` into `web_search`, all
> naming accurately reflects the underlying Tavily API. "Web Crawl" is now reserved
> for the real crawl tool (`tavily_crawl`).

### 4.2 Implementation: Use Tavily Map via `langchain-tavily`

The `langchain-tavily` package (already a dependency at `>=0.2.17`) provides `TavilyMap`
as a ready-to-use `BaseTool` subclass. This follows the exact same pattern as the existing
`tavily_search` (which uses `TavilySearch` from `langchain_tavily`).

**Tavily Map API parameters:**

| Parameter | Type | Description |
|-----------|------|-------------|
| `url` | string | Root URL to map |
| `max_depth` | int | Maximum crawl depth |
| `max_breadth` | int | Maximum links per level |
| `limit` | int | Maximum URLs to return |
| `instructions` | string | Natural language guidance for mapping |
| `select_paths` | list[str] | Regex patterns to include |
| `exclude_domains` | list[str] | Regex patterns to exclude |
| `allow_external` | bool | Map external domains too |

**Tavily Map API response:**

```json
{
  "base_url": "https://docs.example.com",
  "results": ["https://docs.example.com/getting-started", "https://docs.example.com/api", ...],
  "response_time": 2.3
}
```

### 4.3 Implementation

File: `src/retrieval_agent/tools/definitions/web_search/web_map.py` (NEW)

```python
"""Web map tool — discovers URL structure of a website using Tavily Map API."""

import os

import structlog
from langchain_core.tools import BaseTool

logger = structlog.get_logger()


def create_web_map_tool(api_key: str | None = None) -> BaseTool | None:
    """Create web map tool using Tavily Map API.

    Follows the same pattern as create_tavily_search_tool.
    """
    key = api_key or os.environ.get("TAVILY_API_KEY")
    if not key:
        logger.info("tavily_tool_disabled", tool="web_map", reason="TAVILY_API_KEY not set")
        return None

    try:
        from langchain_tavily import TavilyMap

        return TavilyMap(
            tavily_api_key=key,
            name="web_map",
            description=(
                "Discover the page structure of a website. Returns a list of URLs found "
                "on the site without extracting content. WHEN TO USE: when you need to "
                "understand what pages exist on a website, find documentation structure, "
                "or discover available sections. Returns URLs only — use tavily_extract "
                "on specific URLs if you need content."
            ),
        )
    except ImportError:
        logger.warning("langchain_tavily_not_installed")
        return None
    except Exception as e:
        logger.error("web_map_tool_creation_failed", error=str(e))
        return None
```

### 4.4 Configuration

File: `configs/tools.yaml` (updating the placeholder from Spec 009 A1)

```yaml
web_search:
  web_map:
    enabled: true                # changed from false
    display_name: "Web map"
    description: "Discovers the page structure of a website (URLs only, no content extraction)"
    icon: "map"
    status: active               # changed from coming_soon
    example_query: "Map the structure of docs.example.com"
    usage_guidance_for_llm: >
      Use when you need to discover the URL structure of a website. Returns URLs only.
      For content extraction, use tavily_extract on specific URLs instead.
    usage_guidance_for_fe:
      turn_on: "When you want to understand the structure of a website"
      leave_off: "If you already know the specific page you need"
    api_key: ""                  # Falls back to TAVILY_API_KEY env var
```

### 4.5 Registration

File: `src/retrieval_agent/tools/registry/loader.py`

Add to `_load_web_search_tools()`, following the exact pattern of `tavily_search`:

```python
# web_map
web_map_cfg = getattr(web_cfg, "web_map", None)
if web_map_cfg and getattr(web_map_cfg, "enabled", False):
    api_key = getattr(web_map_cfg, "api_key", None)
    tool = create_web_map_tool(api_key=api_key if api_key else None)
    metadata = ToolMetadata(
        id="web_map",
        display_name=getattr(web_map_cfg, "display_name", "Web map"),
        category=ToolCategory.WEB_SEARCH,
        description=getattr(web_map_cfg, "description", "..."),
        icon=getattr(web_map_cfg, "icon", "map"),
        requires_api_key=True,
        status=getattr(web_map_cfg, "status", "active"),
        example_query=getattr(web_map_cfg, "example_query", ""),
        usage_guidance_for_llm=getattr(web_map_cfg, "usage_guidance_for_llm", ""),
        usage_guidance_for_fe=getattr(web_map_cfg, "usage_guidance_for_fe", {}),
    )
    if tool:
        registry.register(tool=tool, metadata=metadata)
    else:
        registry.register_metadata_only(metadata)
```

### 4.6 File Structure

```
src/retrieval_agent/tools/definitions/web_search/
├── __init__.py          ← exports all create_* functions
├── web_search.py        ← unified search (B0, replaces tavily_search.py + tavily_deep.py)
├── tavily_extract.py    ← existing (TavilyExtract)
├── tavily_crawl.py      ← NEW (TavilyCrawl, B1)
└── web_map.py           ← NEW (TavilyMap, B2)
```

### 4.7 Dependencies

**No new dependencies needed.** `TavilyMap` ships with `langchain-tavily` (already at `>=0.2.17`).
Uses the same `TAVILY_API_KEY` environment variable as the other Tavily tools.

### 4.8 Testing

- Unit test: `create_web_map_tool()` returns `BaseTool` when API key set, `None` otherwise
- Unit test: Tool registration and metadata (follows `tavily_search` test pattern)
- Integration test: `GET /api/glass-box/tools` includes `web_map` with `status: "active"`
- Integration test: Tool invocation with mocked Tavily response

---

## 5. B3: `web_research` — Tavily Research Tool

**Priority:** MEDIUM
**Effort:** 1-2 days
**FE impact:** Same as B1 — toggle becomes functional when `status` becomes `"active"`

### 5.1 Purpose

The web research tool runs an autonomous deep research process via the Tavily Research API.
Unlike `web_search` with advanced depth (single search), the Research API autonomously
decomposes a query, runs multiple searches, cross-references findings, and synthesizes a
comprehensive report with citations.

**Use cases:**
- "Research the current competitive landscape for AI coding assistants"
- "What are the latest trends in cloud infrastructure pricing across AWS, Azure, and GCP?"
- "Analyze the regulatory environment for fintech in the EU"

**How it differs from existing tools:**

| Tool | Tavily API | What it does |
|------|-----------|-------------|
| `web_search` | `POST /search` | Single search (LLM picks basic/advanced depth) |
| `tavily_extract` | `POST /extract` | Extract content from specific URLs |
| `tavily_crawl` | `POST /crawl` | Crawl site from root URL, extract multi-page |
| `web_map` | `POST /map` | Discover URLs on a site (no content) |
| **`web_research`** | **`POST /research`** | **Autonomous multi-step research → report** |

### 5.2 Tavily Research API

The Research API is an **async endpoint** — you POST a research request, receive a
`request_id`, then poll or stream for results. The `langchain-tavily` package provides
`TavilyResearch` and `TavilyGetResearch` tools that handle this internally.

**API Parameters:**

| Parameter | Type | Description |
|-----------|------|-------------|
| `input` | string | The research question |
| `model` | string | `"mini"`, `"pro"`, or `"auto"` (default) |
| `citation_format` | string | `"numbered"`, `"mla"`, `"apa"`, `"chicago"` |
| `output_schema` | object | Optional JSON schema for structured output |
| `stream` | bool | Stream intermediate results |
| `timeout` | int | Timeout in seconds |

**API Response (after polling completes):**

```json
{
  "status": "completed",
  "content": "The AI coding assistant market is dominated by...\n\n[1] GitHub...",
  "sources": [
    {"url": "https://...", "title": "..."},
    {"url": "https://...", "title": "..."}
  ]
}
```

### 5.3 Feasibility & Breaking-Change Analysis

**Can we use `TavilyResearch` without breaking anything?**

Yes. The tool follows the exact same pattern as all existing Tavily tools:

1. **Same dependency:** `langchain-tavily>=0.2.17` (already installed)
2. **Same API key:** `TAVILY_API_KEY` (shared with other Tavily tools)
3. **Same registration pattern:** `create_*_tool()` → `ToolMetadata` → `registry.register()`
4. **Same agent binding:** Registered as a `BaseTool`, bound by the agent node like any other tool
5. **No graph changes needed:** The tool is called by the agent like any other tool

**Latency concern:** The Research API takes **30-120 seconds** to complete (it runs multiple
searches and synthesizes results). This is significantly longer than `tavily_search` (~2s).

**Is this acceptable?**
- The existing agent architecture supports long-running tool calls — `web_search` (advanced depth) already
  takes 5-15 seconds, and the AG-UI protocol streams `TOOL_CALL_START` immediately, so the
  FE shows a spinner while the tool executes.
- The `TavilyResearch` `langchain-tavily` wrapper handles the polling loop internally — it
  blocks until the research completes (or times out). From the agent's perspective, it's just
  a slower tool call.
- No streaming of intermediate results is needed in v1 — the FE shows the tool spinner, then
  receives the full report as the tool result.

**What could break?**
- Nothing in the existing codebase. The tool is additive — new file, new config entry, new
  registration call. No existing code is modified.
- The only risk is the Tavily API key tier — the Research API may require a higher-tier plan.
  If the key doesn't support it, the tool creation returns `None` and falls back to
  `register_metadata_only()` (same pattern as when `TAVILY_API_KEY` is missing).

### 5.4 Implementation

File: `src/retrieval_agent/tools/definitions/web_search/web_research.py` (NEW)

```python
"""Web research tool — autonomous deep research using Tavily Research API."""

import os

import structlog
from langchain_core.tools import BaseTool

logger = structlog.get_logger()


def create_web_research_tool(api_key: str | None = None) -> BaseTool | None:
    """Create web research tool using Tavily Research API.

    The Research API autonomously decomposes a query, runs multiple searches,
    cross-references findings, and produces a comprehensive report with citations.
    Takes 30-120 seconds to complete.
    """
    key = api_key or os.environ.get("TAVILY_API_KEY")
    if not key:
        logger.info("tavily_tool_disabled", tool="web_research", reason="TAVILY_API_KEY not set")
        return None

    try:
        from langchain_tavily import TavilyResearch

        return TavilyResearch(
            tavily_api_key=key,
            name="web_research",
            description=(
                "Run an autonomous deep research process that produces a comprehensive "
                "report with citations. WHEN TO USE: complex research questions that "
                "require gathering and synthesizing information from multiple web sources. "
                "Examples: competitive analysis, industry trends, regulatory overviews, "
                "technology comparisons. This tool takes 30-120 seconds — it autonomously "
                "searches multiple sources, cross-references findings, and writes a "
                "detailed report. For simple factual queries, use web_search instead."
            ),
        )
    except ImportError:
        logger.warning("langchain_tavily_not_installed")
        return None
    except Exception as e:
        logger.error("web_research_tool_creation_failed", error=str(e))
        return None
```

### 5.5 Configuration

```yaml
web_search:
  web_research:
    enabled: true
    display_name: "Web research"
    description: "Runs an autonomous deep research process and produces a report with citations"
    icon: "book-open"
    status: active
    example_query: "Research the current competitive landscape for AI coding assistants"
    usage_guidance_for_llm: >
      Use for complex research questions requiring multi-source synthesis. This tool
      autonomously decomposes the query, searches multiple sources, and produces a
      comprehensive report with citations. Takes 30-120 seconds.
    usage_guidance_for_fe:
      turn_on: "When a question requires gathering and synthesizing multiple sources"
      leave_off: "For simple factual lookups or single-source queries"
    api_key: ""                  # Falls back to TAVILY_API_KEY env var
```

### 5.6 Registration

Same pattern as B1 (web_map) — added to `_load_web_search_tools()` in `loader.py`:

```python
# web_research
research_cfg = getattr(web_cfg, "web_research", None)
if research_cfg and getattr(research_cfg, "enabled", False):
    api_key = getattr(research_cfg, "api_key", None)
    tool = create_web_research_tool(api_key=api_key if api_key else None)
    metadata = ToolMetadata(
        id="web_research",
        display_name=getattr(research_cfg, "display_name", "Web research"),
        category=ToolCategory.WEB_SEARCH,
        description=getattr(research_cfg, "description", "..."),
        icon=getattr(research_cfg, "icon", "book-open"),
        requires_api_key=True,
        status=getattr(research_cfg, "status", "active"),
        example_query=getattr(research_cfg, "example_query", ""),
        usage_guidance_for_llm=getattr(research_cfg, "usage_guidance_for_llm", ""),
        usage_guidance_for_fe=getattr(research_cfg, "usage_guidance_for_fe", {}),
    )
    if tool:
        registry.register(tool=tool, metadata=metadata)
    else:
        registry.register_metadata_only(metadata)
```

### 5.7 File Structure

```
src/retrieval_agent/tools/definitions/web_search/
├── __init__.py          ← exports all create_* functions
├── web_search.py        ← unified search (B0)
├── tavily_extract.py    ← existing (TavilyExtract)
├── tavily_crawl.py      ← from B1 (TavilyCrawl)
├── web_map.py           ← from B2 (TavilyMap)
└── web_research.py      ← NEW (TavilyResearch, B3)
```

### 5.8 Dependencies

**No new dependencies needed.** `TavilyResearch` ships with `langchain-tavily` (already at
`>=0.2.17`). Uses the same `TAVILY_API_KEY` environment variable as other Tavily tools.

### 5.9 Error Handling

- **API key tier insufficient:** `TavilyResearch()` constructor may raise — caught by the
  `except Exception` block, returns `None`, tool registered as metadata-only
- **Timeout:** The `langchain-tavily` wrapper handles polling. If the research times out,
  it raises an exception which the agent's `ToolNode` catches and returns as a tool error
- **Partial results:** If the Research API returns partial results (some searches failed),
  it still returns a report — Tavily handles this server-side

### 5.10 Future Enhancement: Streaming

If latency becomes a UX issue, we can later switch to the streaming variant:

```python
stream = client.research(input="...", stream=True)
async for chunk in stream:
    # Emit intermediate AG-UI events
    pass
```

This would require modifying the tool to emit custom AG-UI events mid-execution. Out of
scope for v1 — ship synchronous first, add streaming if 30-120s latency is problematic.

### 5.11 Testing

- Unit test: `create_web_research_tool()` returns `BaseTool` when API key set, `None` otherwise
- Unit test: Tool registration and metadata
- Integration test: `GET /api/glass-box/tools` includes `web_research` with `status: "active"`
- Integration test: Tool invocation with mocked Tavily response
- Latency test: Verify tool completes within 120s timeout

---

## 6. B4: Clarification / Disambiguation Tool — DONE

**Status:** DONE — `RequestClarificationTool` in `utility/request_clarification.py`, registered in loader, configured in `tools.yaml`. 17 unit tests pass (input validation, sync/async execution, schema constraints, package import).
**Priority:** MEDIUM — significant UX improvement for ambiguous queries
**Effort:** 2-3 days
**FE dependency:** FE builds clarification UI AFTER this tool exists

### 6.1 Purpose

The clarification tool allows the agent to ask the user a structured question with pre-defined
options when a query is ambiguous. Instead of guessing or retrieiving against wrong context,
the agent presents 2-6 options and waits for the user's choice.

**Example flow:**

```
User: "Tell me about the rates"
Agent: (calls request_clarification tool)
  → "Which rates do you mean?"
    [ ] Daily rates for Java developers
    [ ] Billing rates by country
    [ ] Exchange rates
    [ ] Something else: ___

User clicks: "Daily rates for Java developers"
Agent: (continues with clarified query) → "Based on the knowledge base..."
```

### 6.2 AG-UI Protocol Flow

The clarification tool is an **internal tool** (not user-toggleable). It uses the standard
AG-UI tool call/result flow. The key difference is that the tool's result comes from user
interaction, not from execution.

```
Agent → TOOL_CALL_START { tool_name: "request_clarification", args: {...} }
Agent → TOOL_CALL_ARGS  { question, options, allow_free_text }
Agent → TOOL_CALL_END

// FE renders clarification UI with options
// User clicks an option or types free text

FE → POST /copilot  (next turn with tool result)
Agent receives → TOOL_RESULT { selected_option: "Daily rates for Java developers" }
Agent → continues with clarified query
```

### 6.3 Input/Output Schema

**Input (tool call args):**

```python
class ClarificationInput(BaseModel):
    question: str = Field(description="The clarification question to ask the user")
    options: list[str] = Field(
        min_length=2,
        max_length=6,
        description="2-6 options for the user to choose from"
    )
    allow_free_text: bool = Field(
        default=True,
        description="Whether to show a free-text input alongside options"
    )
```

**Output (tool result, from user):**

```json
{
  "selected_option": "Daily rates for Java developers",
  "is_free_text": false
}
```

### 6.4 Implementation

File: `src/retrieval_agent/tools/definitions/utility/request_clarification.py` (NEW)

This tool is unique because it does NOT execute any logic — it simply structures the question
for the FE to render. The "execution" is the user's response, which flows back as a tool result
in the next AG-UI turn.

```python
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field
import json


class ClarificationInput(BaseModel):
    question: str = Field(description="The clarification question to ask the user")
    options: list[str] = Field(
        min_length=2, max_length=6,
        description="2-6 options for the user to choose from",
    )
    allow_free_text: bool = Field(default=True)


class RequestClarificationTool(BaseTool):
    name: str = "request_clarification"
    description: str = (
        "Ask the user a clarification question when their query is ambiguous. "
        "Provide 2-6 specific options. Use this BEFORE searching when the query "
        "could mean multiple different things. The user will select an option or "
        "provide free text, and you will receive their choice as the tool result."
    )
    args_schema: type[BaseModel] = ClarificationInput

    async def _arun(
        self,
        question: str,
        options: list[str],
        allow_free_text: bool = True,
    ) -> str:
        return json.dumps({
            "type": "clarification_request",
            "question": question,
            "options": options,
            "allow_free_text": allow_free_text,
        })
```

The tool just returns the structured question. The AG-UI protocol handles the round-trip:
1. Agent calls the tool → AG-UI `TOOL_CALL_*` events
2. FE receives the tool call, sees `request_clarification`, renders the UI
3. User selects an option → FE sends a new message with the tool result
4. Agent receives the result and continues

### 6.5 System Prompt Guidance

Add to `src/retrieval_agent/generation/prompts.py`:

```python
CLARIFICATION_GUIDANCE = """
## Clarification Tool

You have a `request_clarification` tool. Use it when:
- The user's query is ambiguous and could refer to multiple topics
- You're unsure which knowledge base category to search
- The query contains a term that has multiple meanings in the domain

Do NOT use it when:
- The query is clear and specific
- You can make a reasonable assumption (prefer action over clarification)
- The user has already provided context that disambiguates

When using the tool:
- Ask ONE clear question
- Provide 2-6 specific, mutually exclusive options
- Options should cover the most likely interpretations
- Always allow free text as a fallback
- After receiving the answer, proceed with the clarified query — do NOT ask again
"""
```

### 6.6 Configuration

```yaml
utility:
  request_clarification:
    enabled: true
    display_name: "Request clarification"
    description: "Asks the user a clarification question"
    icon: "help-circle"
    internal: true                  # Not shown in user-toggleable tools panel
    domain: ""                      # Empty domain → visible in API but filtered by internal flag
    status: active
    enabled_by_default: true        # Always available to the agent
```

### 6.7 Registration

Because this tool is `internal: true`, it is:
- NOT shown in the FE tools panel (`is_visible_to_frontend` returns false when both
  `internal=true` AND `domain` is non-empty; but here `domain=""` so... review the filter
  logic. The current filter is `not (self.internal and self.domain)` — with empty domain,
  `self.domain` is falsy, so `not (True and "")` = `not False` = `True`. This means it
  WOULD appear. This is the correct behavior — the tool should be visible in the admin/config
  tools list but not user-toggleable.)

**Correction for internal tools visibility:**
The FE should distinguish between:
1. Tools shown in the toggleable panel (user controls on/off)
2. Tools that the agent always has access to (internal, auto-injected)

For `request_clarification`: it should NOT be in the toggle panel. The existing
`is_visible_to_frontend` property may need a separate `is_toggleable` property, or the FE
filters by `internal: false` from the API response.

### 6.8 FE Integration Notes (for FE developer)

After this tool is deployed, the FE needs:

1. **Tool call detection:** When AG-UI `TOOL_CALL_ARGS` contains
   `tool_name: "request_clarification"`, render a clarification UI instead of a spinner.

2. **Clarification UI component:**
   - Show the `question` text
   - Render `options[]` as clickable buttons/cards
   - If `allow_free_text`, show a text input below
   - On selection, send the tool result back as the next AG-UI turn

3. **Tool result format:**
   ```json
   {
     "selected_option": "Daily rates for Java developers",
     "is_free_text": false
   }
   ```

### 6.9 File Structure

```
src/retrieval_agent/tools/definitions/utility/
├── __init__.py
├── analyze_and_plan.py    ← existing
└── request_clarification.py ← NEW
```

### 6.10 Testing

- Unit test: Tool returns structured JSON with question, options, allow_free_text
- Unit test: Input validation (min 2, max 6 options)
- Unit test: Registration as internal tool
- Integration test: Full AG-UI flow — tool call → FE mock → tool result → agent continues
- Prompt test: Agent calls clarification on ambiguous query (e.g., "rates")

---

## 7. Shared Infrastructure

### 7.1 Tool Category

All tools need a `ToolCategory` enum value. Currently defined in
`src/retrieval_agent/tools/registry/models.py`:

```python
class ToolCategory(str, Enum):
    WEB_SEARCH = "web_search"
    KNOWLEDGE_BASE = "knowledge_base"
    ANALYSIS = "analysis"
    UTILITY = "utility"
```

- `web_search` → `WEB_SEARCH` (merged from tavily_search + tavily_deep)
- `tavily_crawl` → `WEB_SEARCH`
- `web_map` → `WEB_SEARCH`
- `web_research` → `WEB_SEARCH`
- `request_clarification` → `UTILITY`

No new categories needed.

### 7.2 Loader Integration

File: `src/retrieval_agent/tools/registry/loader.py`

The `_load_web_search_tools()` function must be updated to handle all 5 web search tools
(web_search, tavily_extract, tavily_crawl, web_map, web_research).
Note: `request_clarification` is a UTILITY tool — loaded in `_load_utility_tools()`.

The existing `_load_web_search_tools()` function registers each tool with exactly the same
pattern used by `tavily_search` today. Replace the `tavily_search` and `tavily_deep` loading
blocks with a single `web_search` block, and add blocks for new tools. Do NOT refactor into
helper functions — keep the flat `getattr` pattern that all other loaders use:

```python
def _load_web_search_tools(registry: ToolRegistry, tools_config: object) -> None:
    from ..definitions.web_search import (
        create_web_search_tool,       # NEW — replaces tavily_search + tavily_deep
        create_tavily_extract_tool,   # existing
        create_tavily_crawl_tool,     # NEW
        create_web_map_tool,          # NEW
        create_web_research_tool,     # NEW
    )

    web_search_config = getattr(tools_config, "web_search", None)
    if web_search_config is None:
        return

    # 1. Web Search (merged from tavily_search + tavily_deep)
    ws_cfg = getattr(web_search_config, "web_search", None)
    if ws_cfg and getattr(ws_cfg, "enabled", False):
        api_key = getattr(ws_cfg, "api_key", None)
        tool = create_web_search_tool(api_key=api_key if api_key else None)
        metadata = ToolMetadata(
            id="web_search",
            display_name=getattr(ws_cfg, "display_name", "Web Search"),
            category=ToolCategory.WEB_SEARCH,
            description=getattr(ws_cfg, "description", "Search the web for current information"),
            long_description=getattr(ws_cfg, "long_description", ""),
            prompt_description=getattr(ws_cfg, "prompt_description", ""),
            icon=getattr(ws_cfg, "icon", "🌐"),
            requires_api_key=True,
            usage_guide=getattr(ws_cfg, "usage_guide", ""),
            max_result_chars=_get_max_result_chars(ws_cfg),
            max_chars_per_chunk=_get_max_chars_per_chunk(ws_cfg),
            fallback_tools=list(getattr(ws_cfg, "fallback_tools", []) or []),
        )
        if tool:
            registry.register(tool, metadata)
        else:
            registry.register_metadata_only(metadata)

    # 2. Tavily Extract (unchanged — same pattern as today)
    # ... keep existing tavily_extract block ...

    # 3. Tavily Crawl (NEW — same pattern)
    crawl_cfg = getattr(web_search_config, "tavily_crawl", None)
    if crawl_cfg and getattr(crawl_cfg, "enabled", False):
        api_key = getattr(crawl_cfg, "api_key", None)
        tool = create_tavily_crawl_tool(api_key=api_key if api_key else None)
        # ... same ToolMetadata pattern with id="tavily_crawl" ...

    # 4. Web Map (NEW — same pattern)
    map_cfg = getattr(web_search_config, "web_map", None)
    if map_cfg and getattr(map_cfg, "enabled", False):
        api_key = getattr(map_cfg, "api_key", None)
        tool = create_web_map_tool(api_key=api_key if api_key else None)
        # ... same ToolMetadata pattern with id="web_map" ...

    # 5. Web Research (NEW — same pattern)
    research_cfg = getattr(web_search_config, "web_research", None)
    if research_cfg and getattr(research_cfg, "enabled", False):
        api_key = getattr(research_cfg, "api_key", None)
        tool = create_web_research_tool(api_key=api_key if api_key else None)
        # ... same ToolMetadata pattern with id="web_research" ...
```

Note: `request_clarification` is a UTILITY tool — it goes in `_load_utility_tools()`, not here.

### 7.3 Agent Tool Binding

File: `src/retrieval_agent/graph/nodes/agent.py`

The `request_clarification` tool should be auto-injected into the agent's tool list if:
- It is registered and executable in the registry
- The user didn't explicitly exclude it

This is similar to how `analyze_and_plan` is handled (always available, not user-toggleable).

### 7.4 Dependencies

| Tool | New Dependencies | Notes |
|------|-----------------|-------|
| web_search | **None** | Merge of existing, same `TavilySearch` class |
| tavily_crawl | **None** | `TavilyCrawl` ships with `langchain-tavily>=0.2.17` (already installed) |
| web_map | **None** | `TavilyMap` ships with `langchain-tavily>=0.2.17` (already installed) |
| web_research | **None** | `TavilyResearch` ships with `langchain-tavily>=0.2.17` (already installed) |
| request_clarification | **None** | Pure Python, no external deps |

**Total new dependencies: 0.** All tools use existing packages.

---

## 8. Dependency Graph

```mermaid
graph TD
    B0["B0: merge web_search / LLM picks depth"] -->|"removes 2 toggles / adds 1"| FE_Search["FE: 'Web Search' / single toggle"]

    A1["Spec 009 A1: tools endpoint / new fields"] -->|adds status / guidance| B1["B1: tavily_crawl / (TavilyCrawl)"]
    A1 -->|adds status / guidance| B2["B2: web_map / (TavilyMap)"]
    A1 -->|adds status / guidance| B3["B3: web_research / (TavilyResearch)"]

    B1 -->|active| FE_Crawl["FE: Web Crawl toggle"]
    B2 -->|active| FE_Map["FE: Web Map toggle"]
    B3 -->|active| FE_Research["FE: Web Research toggle"]
    B4["B4: Clarification tool"] -->|deployed| FE_Clar["FE: Clarification UI"]

    Tavily["TAVILY_API_KEY / shared by all 5"] -->|same key| B0
    Tavily -->|same key| B1
    Tavily -->|same key| B2
    Tavily -->|same key| B3

    LCT["langchain-tavily ≥ 0.2.17 / already installed"] -->|provides| B0
    LCT -->|provides| B1
    LCT -->|provides| B2
    LCT -->|provides| B3

    style B0 fill:#1e40af,color:#fff,stroke:#1e3a8a
    style A1 fill:#0f766e,color:#fff,stroke:#134e4a
    style Tavily fill:#b45309,color:#fff,stroke:#92400e
    style LCT fill:#6d28d9,color:#fff,stroke:#5b21b6
```

---

## 9. File Map

All paths relative to `langgraph-retrieval-agents/`.

| Task | Action | File |
|------|--------|------|
| **B0** | Create | `src/retrieval_agent/tools/definitions/web_search/web_search.py` |
| B0 | Delete | `src/retrieval_agent/tools/definitions/web_search/tavily_search.py` |
| B0 | Delete | `src/retrieval_agent/tools/definitions/web_search/tavily_deep.py` |
| B0 | Modify | `src/retrieval_agent/tools/definitions/web_search/__init__.py` — replace 2 exports with 1 |
| B0 | Modify | `src/retrieval_agent/tools/definitions/__init__.py` — update re-exports |
| B0 | Modify | `src/retrieval_agent/tools/registry/loader.py` — replace 2 loaders with 1 |
| B0 | Modify | `configs/tools.yaml` — replace 2 sections with 1 |
| B0 | Modify | `src/retrieval_agent/core/config.py` — remove `tavily_search`/`tavily_deep` fields, add `web_search`/`tavily_crawl`/`web_map`/`web_research` fields on `WebSearchToolsConfig` |
| B0 | Modify | `src/retrieval_agent/context/history_formatter.py` — tool name refs |
| B0 | Modify | `tests/unit/test_tool_registry.py`, `test_tool_loader.py`, `test_tool_definitions.py` |
| B0 | Modify | `tests/integration/test_live_agui.py`, `test_context_integration.py` |
| B0 | Modify | `docs/architecture/overview.md`, `docs/best-practices/copilotkit.md` |
| **B1** | Create | `src/retrieval_agent/tools/definitions/web_search/tavily_crawl.py` |
| B1 | Modify | `src/retrieval_agent/tools/definitions/web_search/__init__.py` — add export |
| B1 | Modify | `configs/tools.yaml` — add tavily_crawl section |
| B1 | Modify | `src/retrieval_agent/tools/registry/loader.py` — add loader function |
| **B2** | Create | `src/retrieval_agent/tools/definitions/web_search/web_map.py` |
| B2 | Modify | `configs/tools.yaml` — add web_map section |
| B2 | Modify | `src/retrieval_agent/tools/registry/loader.py` — add loader |
| **B3** | Create | `src/retrieval_agent/tools/definitions/web_search/web_research.py` |
| B3 | Modify | `configs/tools.yaml` — add web_research section |
| B3 | Modify | `src/retrieval_agent/tools/registry/loader.py` — add loader |
| **B4** | Create | `src/retrieval_agent/tools/definitions/utility/request_clarification.py` |
| B4 | Create | `src/retrieval_agent/tools/definitions/utility/__init__.py` |
| B4 | Modify | `configs/tools.yaml` — add clarification config |
| B4 | Modify | `src/retrieval_agent/tools/registry/loader.py` — add loader |
| B4 | Modify | `src/retrieval_agent/generation/prompts.py` — clarification guidance |
| B4 | Modify | `src/retrieval_agent/graph/nodes/agent.py` — auto-inject tool |
| All | Create | `tests/unit/tools/test_tavily_crawl.py` |
| All | Create | `tests/unit/tools/test_web_map.py` |
| All | Create | `tests/unit/tools/test_web_research.py` |
| All | Create | `tests/unit/tools/test_request_clarification.py` |

### Final File Structure After All Changes

```
src/retrieval_agent/tools/definitions/web_search/
├── __init__.py              ← exports all 5 create_* functions
├── web_search.py            ← Unified search (B0, replaces tavily_search.py + tavily_deep.py)
├── tavily_extract.py        ← TavilyExtract — EXISTING, unchanged
├── tavily_crawl.py          ← TavilyCrawl — NEW (B1)
├── web_map.py               ← TavilyMap — NEW (B2)
└── web_research.py          ← TavilyResearch — NEW (B3)

src/retrieval_agent/tools/definitions/utility/
├── __init__.py              ← NEW
├── analyze_and_plan.py      ← EXISTING
└── request_clarification.py ← NEW (B4)

DELETED files:
├── tavily_search.py         ← replaced by web_search.py
└── tavily_deep.py           ← replaced by web_search.py
```
