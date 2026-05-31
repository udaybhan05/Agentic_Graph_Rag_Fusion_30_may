# Contract: Configuration

> **Updated**: February 2026

## Overview

The retrieval agent uses a layered configuration system built on Pydantic Settings. Configuration comes from four sources with explicit priority ordering.

## Priority Order (Highest Wins)

```mermaid
flowchart TB
    ENV["1. REAL ENV VARS<br/>Set in shell, K8s manifest, or CI/CD"]
    ENV --> DOTENV["2. .env FILE<br/>Local development overrides"]
    DOTENV --> YAML["3. configs/*.yaml<br/>Versioned default configuration"]
    YAML --> DEFAULTS["4. PYDANTIC DEFAULTS<br/>Hardcoded fallbacks in code"]

    style ENV fill:#fee2e2,stroke:#dc2626,color:#7f1d1d
    style DOTENV fill:#fef3c7,stroke:#d97706,color:#78350f
    style YAML fill:#fef9c3,stroke:#ca8a04,color:#713f12
    style DEFAULTS fill:#dbeafe,stroke:#2563eb,color:#1e3a5f
```

A real environment variable always wins over a `.env` file value, which always wins over a YAML file value, which always wins over a Pydantic field default.

## Naming Convention

All internal configuration variables use `__` (double underscore) as a nested delimiter, matching the YAML structure:

```yaml
# configs/generation.yaml
generation:
  model: "vertex_ai/gemini-2.5-flash"
  temperature: 0.3
  google:
    project: ""
```

Translates to environment variables:

```bash
GENERATION__MODEL=vertex_ai/gemini-2.5-flash
GENERATION__TEMPERATURE=0.3
GENERATION__GOOGLE__PROJECT=my-gcp-project
```

## Configuration Sections

| Section | YAML File | Key Variables | Description |
|---------|-----------|---------------|-------------|
| `knowledge_base` | `settings.yaml` | `KNOWLEDGE_BASE__BASE_URL` | KB API connection |
| `generation` | `generation.yaml` | `GENERATION__MODEL`, `GENERATION__TEMPERATURE` | LLM settings |
| `checkpointer` | `infra.yaml` | `CHECKPOINTER__BACKEND`, `CHECKPOINTER__POSTGRES_URL` | Conversation storage |
| `tools.personal_rag` | `tools.yaml` | `TOOLS__PERSONAL_RAG__BASE_URL`, `TOOLS__PERSONAL_RAG__ENABLED` | Personal RAG service |
| `tools.domains.*` | `tools.yaml` | `TOOLS__DOMAINS__LEGAL__BASE_URL` | Domain KB endpoints |
| `observability` | `infra.yaml` | `OBSERVABILITY__ENDPOINT`, `OBSERVABILITY__ENABLED` | Phoenix tracing |
| `graph` | `infra.yaml` | `GRAPH__RECURSION_LIMIT` | LangGraph workflow |

## GKE / Kubernetes Deployment

Set environment variables in your deployment manifest:

```yaml
# k8s deployment.yaml
containers:
  - name: retrieval-agent
    env:
      # Required
      - name: GENERATION__MODEL
        value: "vertex_ai/gemini-2.5-flash"
      - name: GENERATION__GOOGLE__PROJECT
        value: "your-gcp-project"

      # Knowledge Base
      - name: KNOWLEDGE_BASE__BASE_URL
        value: "http://agentic-kb.ignition-internal.svc.cluster.local:8000"

      # Personal RAG
      - name: TOOLS__PERSONAL_RAG__BASE_URL
        value: "http://personal-mini-rag.ignition-internal.svc.cluster.local:8000"

      # Conversation persistence
      - name: CHECKPOINTER__BACKEND
        value: "postgres"
      - name: CHECKPOINTER__POSTGRES_URL
        valueFrom:
          secretKeyRef:
            name: retrieval-agent-secrets
            key: postgres-url

      # Observability (optional)
      - name: OBSERVABILITY__ENDPOINT
        value: "http://phoenix.monitoring.svc.cluster.local:6006/v1/traces"
      - name: OBSERVABILITY__PROJECT_NAME
        value: "retrieval-agent-prod"
      - name: OBSERVABILITY__TRACE_CONTENT
        value: "false"  # metadata only in production (no PII)

      # Third-party SDKs (flat names — read directly by external libraries)
      - name: GOOGLE_CLOUD_PROJECT
        value: "your-gcp-project"
      - name: TAVILY_API_KEY
        valueFrom:
          secretKeyRef:
            name: retrieval-agent-secrets
            key: tavily-api-key
```

## Third-Party SDK Variables

These variables are read directly by external libraries from `os.environ` and must keep their flat names:

| Variable | Library | Purpose |
|----------|---------|---------|
| `GOOGLE_CLOUD_PROJECT` | Google Cloud SDK | GCP project ID |
| `GOOGLE_CLOUD_LOCATION` | Google Cloud SDK | GCP region (default: `europe-west4`) |
| `TAVILY_API_KEY` | Tavily SDK | Web search API key |
| `GOOGLE_API_KEY` | Google Generative AI | Gemini API key (non-Vertex) |
| `OPENAI_API_KEY` | OpenAI SDK | OpenAI models via LiteLLM |
| `ANTHROPIC_API_KEY` | Anthropic SDK | Anthropic models via LiteLLM |

These are **not** part of our Pydantic config model. They are loaded into `os.environ` from `.env` via `dotenv` for local development.

## Docker Compose

Docker Compose files use the same `__` convention:

```yaml
# docker-compose.yml
services:
  retrieval-agent:
    environment:
      KNOWLEDGE_BASE__BASE_URL: "http://mock-kb:8000"
      CHECKPOINTER__BACKEND: "postgres"
      CHECKPOINTER__POSTGRES_URL: "postgresql://user:pass@postgres:5432/db"
      GENERATION__MODEL: "vertex_ai/gemini-2.5-flash"
```

## Validation

To verify configuration is loading correctly:

```bash
# Check what the agent sees
curl -s http://localhost:8001/api/internal/config | jq .

# Test a specific override
GENERATION__MODEL=gpt-4o uv run python -c "
from retrieval_agent.core.config import get_settings
s = get_settings()
print(s.generation.model)  # Should print: gpt-4o
"
```

## YAML File Structure

```
configs/
├── settings.yaml      # KB URLs, retrieval params, fusion config
├── generation.yaml    # LLM model, temperature, max_tokens
├── tools.yaml         # Tool registry (domains, web, utility, personal)
└── infra.yaml         # Checkpointer, routing, logging, rate limiting
```

Files are loaded alphabetically. When keys overlap across files, later files win.

## Related

- [`env.example`](../../env.example) — Full environment variable reference
- [CHECKPOINT_STORAGE.md](./CHECKPOINT_STORAGE.md) — Checkpointer configuration
- [PERSONAL_RAG.md](./PERSONAL_RAG.md) — Personal RAG service configuration
