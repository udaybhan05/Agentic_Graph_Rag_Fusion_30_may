# Implementation Plan: Perplexity Sonar Web Search Tools

**Branch**: `001-perplexity-sonar-tools` | **Date**: 2026-04-14 | **Spec**: [spec.md](spec.md)
**Input**: Feature specification from `/specs/001-perplexity-sonar-tools/spec.md`

## Summary

Add four Perplexity Sonar web search tools to the RAG agent via direct httpx API calls, following the existing tool factory pattern. Each tool maps to a different Sonar model (sonar, sonar-pro, sonar-deep-research, sonar-reasoning-pro) and shares a singleton `PerplexityClient` for connection pooling. Tools coexist with Tavily in the registry, with Perplexity positioned as the configurable default. Zero new dependencies — httpx is already in the project.

## Technical Context

**Language/Version**: Python 3.13+
**Primary Dependencies**: LangGraph 1.0+, LangChain Core (BaseTool, StructuredTool), httpx 0.27+, structlog 24.0+, Pydantic
**Storage**: N/A (stateless tools)
**Testing**: pytest (unit + integration)
**Target Platform**: Linux container (K8s), macOS (dev)
**Project Type**: Single Python package
**Performance Goals**: Quick search <10s, ask/reasoning <30s, deep research <120s per tool invocation
**Constraints**: No new dependencies, no new containers, no Node.js runtime, single Bearer token auth
**Scale/Scope**: 5 new files, 4 modified files, ~400 lines of new code

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

No project constitution has been ratified (template is unfilled). No gates to evaluate. Proceeding.

## Project Structure

### Documentation (this feature)

```text
specs/001-perplexity-sonar-tools/
├── plan.md              # This file
├── spec.md              # Feature specification
├── research.md          # Phase 0: research findings
├── data-model.md        # Phase 1: entity model
├── quickstart.md        # Phase 1: development quickstart
├── contracts/
│   └── tool-contracts.md # Phase 1: tool input/output contracts
└── checklists/
    └── requirements.md  # Spec quality checklist
```

### Source Code (repository root)

```text
src/retrieval_agent/tools/definitions/web_search/
├── __init__.py                    # MODIFIED: export 4 new factory functions
├── _perplexity_client.py          # NEW: shared async client singleton
├── perplexity_search.py           # NEW: quick search (sonar)
├── perplexity_ask.py              # NEW: comprehensive Q&A (sonar-pro)
├── perplexity_research.py         # NEW: deep research (sonar-deep-research)
└── perplexity_reason.py           # NEW: reasoning (sonar-reasoning-pro)

src/retrieval_agent/tools/registry/
└── loader.py                      # MODIFIED: register 4 Perplexity tools

configs/
└── tools.yaml                     # MODIFIED: add 4 Perplexity config blocks

docker-compose.yml                 # MODIFIED: add PERPLEXITY_API_KEY env var

tests/
├── unit/tools/web_search/
│   ├── test_perplexity_client.py  # NEW: client unit tests
│   ├── test_perplexity_search.py  # NEW: factory + tool tests
│   ├── test_perplexity_ask.py     # NEW: factory + tool tests
│   ├── test_perplexity_research.py # NEW: factory + tool tests
│   └── test_perplexity_reason.py  # NEW: factory + tool tests
└── integration/
    └── test_perplexity_tools.py   # NEW: live API integration tests
```

**Structure Decision**: Extends existing `tools/definitions/web_search/` package — follows the established pattern where each web search variant has its own module with a factory function. No new top-level directories needed.

## Implementation Phases

### Phase 1: Shared Client (`_perplexity_client.py`)

**Priority**: Foundation — all tools depend on this.

Create `PerplexityClient` class:
- `httpx.AsyncClient` with connection pooling (20 connections, 30s keepalive)
- `complete(model, query, system_prompt, timeout, search_context_size)` method
- Request: `POST /chat/completions` with OpenAI-compatible format
- Response parsing: extract `choices[0].message.content`, `citations`, `search_results`
- Strip `<think>...</think>` blocks from reasoning model output
- Error handling: return error strings (not exceptions) for 401, 429, 5xx, timeout
- `get_perplexity_client(api_key)` module-level singleton with thread-safe lazy init
- Auth: `Authorization: Bearer {api_key}` header

**Output format** from `complete()`:
```python
{
    "answer": "...",       # Answer text with [N] markers
    "citations": ["..."],  # URL list
    "search_results": [{   # Structured results
        "title": "...",
        "url": "...",
        "date": "...",
        "snippet": "..."
    }],
    "usage": {"prompt_tokens": N, "completion_tokens": N}
}
```

### Phase 2: Four Tool Factories

Each tool follows identical structure (only model, timeout, descriptions differ):

| File | Factory | Model | Timeout | max_result_chars | Tier |
|------|---------|-------|---------|------------------|------|
| `perplexity_search.py` | `create_perplexity_search_tool()` | `sonar` | 10s | 12,000 | Tier 1 (enabled by default) |
| `perplexity_ask.py` | `create_perplexity_ask_tool()` | `sonar-pro` | 30s | 15,000 | Tier 1 (enabled by default) |
| `perplexity_research.py` | `create_perplexity_research_tool()` | `sonar-deep-research` | 120s | 30,000 | Tier 2 (user-opted-in) |
| `perplexity_reason.py` | `create_perplexity_reason_tool()` | `sonar-reasoning-pro` | 30s | 15,000 | Tier 2 (user-opted-in) |

Each factory:
1. Takes `api_key: str | None = None`
2. Falls back to `PERPLEXITY_API_KEY` env var
3. Returns `None` if no key (logs info via structlog)
4. Returns `StructuredTool.from_function()` with Pydantic input schema
5. Async coroutine calls `get_perplexity_client(api_key).complete()`
6. Formats output as: `{answer}\n\nSources:\n[1] {url}\n...`

### Phase 3: Registration & Configuration

**`loader.py`** — add to `_load_web_search_tools()`:
- Import 4 factory functions
- Add 4 `_load_single_web_tool()` calls after existing web search registrations
- Tool IDs: `perplexity_search`, `perplexity_ask`, `perplexity_research`, `perplexity_reason`

**`tools.yaml`** — add 4 config blocks under `web_search:`:
- Each with: enabled, api_key, model, timeout_seconds, max_result_chars, display_name, description, prompt_description, usage_guidance_for_llm, usage_guidance_for_fe, example_query, icon, status, fallback_tools
- **Two-tier `enabled_by_default`**: Tier 1 tools (perplexity_search, perplexity_ask) set `enabled_by_default: true`. Tier 2 tools (perplexity_research, perplexity_reason) set `enabled_by_default: false` — visible in frontend but user must toggle ON. Deep research is too slow/expensive for agent-autonomous use.
- Perplexity search's `usage_guidance_for_llm` starts with "PREFERRED web search tool"
- Update existing `web_search` (Tavily) tool: set `enabled_by_default: false`, update `prompt_description` to "Alternative web search"

**`__init__.py`** — add exports for 4 factory functions

**`docker-compose.yml`** — add `PERPLEXITY_API_KEY: "${PERPLEXITY_API_KEY:-}"` to environment

### Phase 4: Testing

**Unit tests** (mocked httpx):
- Client: auth header, request format, response parsing, error handling (401, 429, 5xx, timeout), `<think>` block stripping, singleton behavior
- Each factory: returns None without key, returns BaseTool with key, correct tool name/description, output formatting

**Integration tests** (live API, gated on `PERPLEXITY_API_KEY`):
- Each tool returns answer with citations for a simple query
- Tool discovery via `GET /api/v1/tools`
- Graceful degradation without API key

### Phase 5: Documentation & Deployment

- Update `docker-compose.yml` with env var
- K8s: Add `PERPLEXITY_API_KEY` as Secret, inject into pod spec (same pattern as `TAVILY_API_KEY`)
- Ensure network policy allows egress to `api.perplexity.ai:443`

## Files Changed Summary

### New Files (5 source + 6 test)

| File | Purpose | ~Lines |
|------|---------|--------|
| `tools/definitions/web_search/_perplexity_client.py` | Shared async client | ~100 |
| `tools/definitions/web_search/perplexity_search.py` | Quick search factory | ~60 |
| `tools/definitions/web_search/perplexity_ask.py` | Ask factory | ~60 |
| `tools/definitions/web_search/perplexity_research.py` | Deep research factory | ~60 |
| `tools/definitions/web_search/perplexity_reason.py` | Reasoning factory | ~60 |
| `tests/unit/tools/web_search/test_perplexity_client.py` | Client unit tests | ~120 |
| `tests/unit/tools/web_search/test_perplexity_search.py` | Search tool tests | ~60 |
| `tests/unit/tools/web_search/test_perplexity_ask.py` | Ask tool tests | ~60 |
| `tests/unit/tools/web_search/test_perplexity_research.py` | Research tool tests | ~60 |
| `tests/unit/tools/web_search/test_perplexity_reason.py` | Reason tool tests | ~60 |
| `tests/integration/test_perplexity_tools.py` | Integration tests | ~80 |

### Modified Files (4)

| File | Change | ~Lines |
|------|--------|--------|
| `tools/definitions/web_search/__init__.py` | Add 4 factory exports | ~8 |
| `tools/registry/loader.py` | Add 4 `_load_single_web_tool()` calls + imports | ~25 |
| `configs/tools.yaml` | Add 4 Perplexity config blocks | ~120 |
| `docker-compose.yml` | Add `PERPLEXITY_API_KEY` env var | ~1 |

### Unchanged (no modifications needed)

- `tool_node.py` — generic, handles any BaseTool; result capping works via max_result_chars
- `config.py` — `SingleToolConfig(extra="allow")` accepts arbitrary fields
- `agent.py`, `reflect.py`, `finalize.py` — tool-agnostic graph nodes
- `pyproject.toml` — no new dependencies
- Observability — tools auto-traced via LangGraph ToolNode instrumentation + Phoenix

## Risks and Mitigations

| Risk | Impact | Mitigation |
|------|--------|------------|
| `sonar-deep-research` exceeds 120s | Tool returns timeout error | 120s timeout per spec; agent communicates timeout to user; async API deferred to future |
| Perplexity rate limit (429) | Tool invocation fails | Returns error string to agent; `fallback_tools` routes to Tavily |
| API response format changes | Tool breaks silently | Defensive parsing; log warnings on unexpected structure |
| Cost runaway (deep research) | High API bill | Each tool independently toggleable in config |
| Connection pool exhaustion | All Perplexity tools timeout | Singleton client with 20-connection pool (more than sufficient) |

## Complexity Tracking

No constitution violations to justify — feature follows all existing patterns.
