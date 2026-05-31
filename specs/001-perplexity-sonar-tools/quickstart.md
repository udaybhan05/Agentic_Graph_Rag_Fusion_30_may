# Quickstart: Perplexity Sonar Tools

**Branch**: `001-perplexity-sonar-tools` | **Date**: 2026-04-14

## Prerequisites

1. Perplexity API key from [console.perplexity.ai](https://console.perplexity.ai)
2. Existing development environment (`uv sync` completed)

## Setup

### 1. Set API Key

```bash
export PERPLEXITY_API_KEY="pplx-xxxxxxxxxxxxxxxxxxxx"
```

### 2. Verify Configuration

In `configs/tools.yaml`, ensure the Perplexity tools are enabled:

```yaml
tools:
  web_search:
    perplexity_search:
      enabled: true
    perplexity_ask:
      enabled: true
    perplexity_research:
      enabled: true
    perplexity_reason:
      enabled: true
```

### 3. Start the Agent

```bash
make agent-real
```

### 4. Verify Tool Registration

```bash
curl -s http://localhost:8000/api/v1/tools | python -m json.tool
```

All four Perplexity tools should appear in the response alongside existing tools.

## Test Queries

### Quick Search (perplexity_search)
```bash
curl -X POST http://localhost:8000/api/internal/query \
  -H "Content-Type: application/json" \
  -d '{
    "query": "What is the current Bitcoin price?",
    "user_context": {"user_id": "test-user"},
    "tools": [{"name": "perplexity_search", "description": "Web search", "parameters": {"type": "object", "properties": {}}}]
  }'
```

### Comprehensive Ask (perplexity_ask)
```bash
curl -X POST http://localhost:8000/api/internal/query \
  -H "Content-Type: application/json" \
  -d '{
    "query": "Explain how large language models handle context windows",
    "user_context": {"user_id": "test-user"},
    "tools": [{"name": "perplexity_ask", "description": "Comprehensive Q&A", "parameters": {"type": "object", "properties": {}}}]
  }'
```

### Deep Research (perplexity_research)
```bash
# Note: This may take up to 120 seconds
curl -X POST http://localhost:8000/api/internal/query \
  -H "Content-Type: application/json" \
  --max-time 180 \
  -d '{
    "query": "Compare the regulatory frameworks for AI across EU, US, and China",
    "user_context": {"user_id": "test-user"},
    "tools": [{"name": "perplexity_research", "description": "Deep research", "parameters": {"type": "object", "properties": {}}}]
  }'
```

### Reasoning (perplexity_reason)
```bash
curl -X POST http://localhost:8000/api/internal/query \
  -H "Content-Type: application/json" \
  -d '{
    "query": "Based on current economic indicators, what sectors are most likely to outperform in Q3 2026?",
    "user_context": {"user_id": "test-user"},
    "tools": [{"name": "perplexity_reason", "description": "Reasoning with evidence", "parameters": {"type": "object", "properties": {}}}]
  }'
```

## Verify Graceful Degradation

```bash
# Unset key and restart
unset PERPLEXITY_API_KEY
make agent-real

# Verify tools are metadata-only (not executable)
curl -s http://localhost:8000/api/v1/tools | python -m json.tool
# Perplexity tools should show but not be executable

# Verify agent still works with Tavily
curl -X POST http://localhost:8000/api/internal/query \
  -H "Content-Type: application/json" \
  -d '{
    "query": "Latest news today",
    "user_context": {"user_id": "test-user"},
    "tools": [{"name": "web_search", "description": "Web search", "parameters": {"type": "object", "properties": {}}}]
  }'
```

## Switching Default Provider

To make Tavily the default instead of Perplexity, update `configs/tools.yaml`:

```yaml
tools:
  web_search:
    web_search:
      enabled: true
      usage_guidance_for_llm: "PREFERRED web search tool..."
    perplexity_search:
      enabled: true
      usage_guidance_for_llm: "Alternative web search. Use when web_search is unavailable..."
```

## Verification Checklist

- [ ] All 4 Perplexity tools appear in `GET /api/v1/tools`
- [ ] Quick search returns answer with citations within 10s
- [ ] Ask returns comprehensive answer within 30s
- [ ] Research returns multi-source synthesis within 120s
- [ ] Reasoning returns analytical answer within 30s
- [ ] Without API key: tools disabled, no startup errors
- [ ] Tavily tools still work alongside Perplexity
- [ ] `make lint` passes
- [ ] `make test` passes (unit tests)
