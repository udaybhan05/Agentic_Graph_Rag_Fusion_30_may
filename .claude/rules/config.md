---
paths:
  - "configs/**/*.yaml"
  - "src/retrieval_agent/core/config.py"
---

# Configuration Conventions

- Framework: `pydantic_settings.BaseSettings` with YAML sources
- Priority (highest wins): env vars > `.env` > YAML files (configs/) > Pydantic field defaults
- Env var nesting: `__` delimiter (e.g., `KNOWLEDGE_BASE__TIMEOUT_SECONDS=60`)
- Singleton: `@lru_cache` on `get_settings()`
- YAML files: `settings.yaml`, `tools.yaml`, `generation.yaml`, `infra.yaml`, `evaluation.yaml`
- Nested models: compose via Pydantic models (`KnowledgeBaseConfig`, `DataSourceConfig`, etc.)
- Mutable defaults: `Field(default_factory=list)` — never bare `[]` or `{}`
- Extensibility: `ConfigDict(extra="allow")` on config sections that accept arbitrary keys
