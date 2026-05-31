---
paths:
  - "src/retrieval_agent/tools/**/*.py"
---

# Tool Definition Conventions

- Creation: `StructuredTool.from_function(coroutine=async_fn, name=..., description=..., args_schema=InputModel)`
- Input schemas: Pydantic `BaseModel` with `Field(description="...")`
- Dynamic tools: factory pattern — `create_domain_search_tool(domain_id, description, base_url)`
- Result type: `Result[SuccessType, ErrorType]` from `core.types` (Success/Failure pattern)
- Conditional creation: return `None` when config/keys missing (e.g., `create_api_tool(api_key)`)
- Registration: YAML-driven discovery via `tools/registry/loader.py`
- Tool configs: defined in `configs/tools.yaml` with domain routing
- Invocation: `await tool.ainvoke({"param": value})`
