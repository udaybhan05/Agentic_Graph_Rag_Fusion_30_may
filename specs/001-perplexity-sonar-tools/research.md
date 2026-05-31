# Research: Perplexity Sonar Tools

**Branch**: `001-perplexity-sonar-tools` | **Date**: 2026-04-14

## R1: Perplexity Sonar API Integration Approach

**Decision**: Direct httpx calls to `https://api.perplexity.ai/chat/completions` (OpenAI-compatible endpoint)

**Rationale**:
- The API is OpenAI-compatible (`POST /chat/completions` with Bearer token auth)
- httpx 0.27+ is already a project dependency — zero new deps
- The Perplexity MCP server is a stdio-based Node.js process designed for IDE integrations, not server-to-server calls
- Adding MCP would require Node.js runtime, subprocess management, and output format normalization — all unnecessary given we already have a tool orchestration layer

**Alternatives considered**:
- Perplexity MCP server (`@perplexity-ai/mcp-server`): Rejected — adds Node.js dependency, subprocess complexity, no HTTP transport option
- Perplexity Python SDK: Rejected — thin wrapper over the same REST API; adds dependency risk for ~60 lines of httpx code
- OpenAI SDK with custom base URL: Rejected — would work but adds heavy dependency for one provider

## R2: 4 Sonar Model Mapping

**Decision**: Four separate tools, each mapping to one Sonar model

| Tool ID | Model ID | Use Case | Timeout |
|---------|----------|----------|---------|
| `perplexity_search` | `sonar` | Fast factual web search | 10s |
| `perplexity_ask` | `sonar-pro` | Comprehensive Q&A with citations | 30s |
| `perplexity_research` | `sonar-deep-research` | Multi-source deep research | 120s |
| `perplexity_reason` | `sonar-reasoning-pro` | Chain-of-thought reasoning with evidence | 30s |

**Rationale**:
- Separate tools give the agent LLM clear selection signals via distinct descriptions
- Independent enablement per tool in config (cost control)
- Different `max_result_chars` budgets per tool type (search: 12K, research: 30K)
- Existing `fallback_tools` mechanism works per-tool (e.g., `perplexity_search` -> `web_search`)

**Alternatives considered**:
- Single tool with mode parameter: Rejected — agent would need to understand internal taxonomy; can't independently toggle or set result budgets per mode

## R3: Shared Client Singleton Pattern

**Decision**: `_perplexity_client.py` module with `PerplexityClient` class and `get_perplexity_client()` singleton accessor

**Rationale**:
- All 4 tools share base URL, auth header, request format, and response parsing
- `httpx.AsyncClient` connection pooling only benefits when shared across calls
- Matches existing `KnowledgeBaseClient` pattern (lazy init, thread-safe, double-checked locking)
- Centralizes error handling (429, 5xx, timeout) in one place

**Alternatives considered**:
- Reuse `KnowledgeBaseClient`: Rejected — that client carries AKB-specific headers (`X-User-ID`, `X-Proxy-Secret`); coupling would pollute both clients
- Inline httpx per tool: Rejected — duplicates auth/error logic 4x, wastes connections

## R4: Perplexity API Response Format

**Decision**: Parse `citations` array and `search_results` array from response; format as plain text with numbered source references

**Key findings**:
- Response includes `choices[0].message.content` (answer text with inline `[1]`, `[2]` markers)
- `citations`: flat array of URL strings (1-indexed from answer text)
- `search_results`: parallel array with `title`, `url`, `date`, `snippet` per result
- Both arrays maintain same ordering
- Citations are returned by default — no opt-in parameter needed

**Tool output format**: 
```
{answer text with inline citations}

Sources:
[1] {url}
[2] {url}
...
```

This matches the existing web search tool output pattern that the agent's finalize node expects.

## R5: Result Capping Strategy

**Decision**: `max_chars_per_chunk: 0` for all Perplexity tools; use only `max_result_chars`

**Rationale**:
- Perplexity returns a single synthesized answer (not a JSON array of search results like Tavily)
- Per-chunk capping in `tool_node.py` phase 1 expects arrays of results — not applicable here
- Overall `max_result_chars` cap (phase 2) is the correct safety net

**Budgets**:
- `perplexity_search`: 12,000 chars
- `perplexity_ask`: 15,000 chars
- `perplexity_research`: 30,000 chars
- `perplexity_reason`: 15,000 chars

## R6: Provider Coexistence and Default Preference

**Decision**: Both Perplexity and Tavily registered simultaneously. Perplexity positioned as default via `usage_guidance_for_llm` wording. Configurable by enabling/disabling either provider's tools.

**Rationale**:
- The agent selects tools based on descriptions (no hardcoded default) — "default" is a soft preference via wording like "PREFERRED web search tool"
- Tavily provides complementary capabilities: raw search results (vs Perplexity's synthesized answers), URL extraction (`tavily_extract` has no Perplexity equivalent)
- Bidirectional `fallback_tools` ensure graceful degradation if one provider errors

**How to switch default**: Change `usage_guidance_for_llm` in tools.yaml to position Tavily as preferred and Perplexity as alternative. Or disable Perplexity tools entirely.

## R7: Deep Research Async Consideration

**Decision**: Use synchronous API with 120s timeout for v1. Async endpoint deferred to future enhancement.

**Rationale**:
- Perplexity offers async endpoint (`POST /v1/async/sonar` + polling) for deep research
- Synchronous calls with 120s timeout handle most research queries adequately
- Async polling would require new patterns (background task, status checking) not present in current tool execution model
- The LangGraph tool node expects tools to return results synchronously — async polling would need architectural changes

**Risk**: Complex research queries may exceed 120s. Mitigation: tool returns timeout error; agent communicates to user.

## R8: Rate Limits

**Decision**: No client-side rate limiting. API 429 responses treated as standard tool errors.

**Key findings** (by tier):
- sonar/sonar-pro/sonar-reasoning-pro: 50 RPM (Tier 0) up to 4,000 RPM (Tier 5)
- sonar-deep-research: 5 RPM (Tier 0) up to 100 RPM (Tier 5)
- Rate limiting uses leaky bucket design (burst-friendly)

**Rationale**: Current agent traffic volume is well within even Tier 0 limits. Client-side rate limiting adds complexity without benefit. If the team hits limits, they upgrade tier or the tool returns a clear error.
