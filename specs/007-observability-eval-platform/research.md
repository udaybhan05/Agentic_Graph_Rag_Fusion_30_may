# Research: Observability & Evaluation Platform

**Feature**: 007-observability-eval-platform
**Date**: 2026-04-03
**Status**: Complete

## R-1: Background Async Evaluation Pattern

### Decision
Use `asyncio.create_task()` with `suppress_tracing()` context manager and a per-query bounded semaphore (`asyncio.Semaphore(concurrency)`).

### Rationale
- `asyncio.create_task()` is already used in the codebase (`copilot.py` line 1075 for `_upsert_conversation_metadata`) — proven pattern.
- `suppress_tracing()` from `openinference.instrumentation` prevents eval LLM calls from being traced to the agent project. Already imported and available in `src/retrieval_agent/observability/decorators.py`.
- Per-query semaphore bounds concurrent eval LLM calls to `concurrency` (default 3), preventing resource exhaustion.
- No global semaphore needed for v1 — sampling rate provides system-wide load control. If needed later, a global `asyncio.Semaphore` can be added as a config-driven enhancement.

### Alternatives Considered
1. **Background worker queue (Celery/RQ)**: Rejected — adds infrastructure dependency, overkill for fire-and-forget LLM calls within the same process.
2. **Second TracerProvider for eval**: Rejected — complex OTEL configuration, `suppress_tracing()` is simpler and already available.
3. **Post-response middleware**: Rejected — FastAPI middleware runs before response is sent; we need the graph result which is only available inside the handler.
4. **Starlette background tasks (`BackgroundTasks`)**: Viable alternative but `asyncio.create_task()` is more explicit and matches existing codebase pattern. BackgroundTasks runs after response is sent, which is also correct timing but adds framework coupling.

---

## R-2: Eval Script Project Separation Mechanism

### Decision
Each eval script sets `os.environ.setdefault("OBSERVABILITY__PROJECT_NAME", "retrieval-agent-eval")` as the first line before importing `register_tracing()`.

### Rationale
- `setdefault` respects any externally set value (ConfigMap on GKE, `.env` locally) while providing a sensible default.
- `register_tracing()` reads `OBSERVABILITY__PROJECT_NAME` via `ObservabilityConfig` Pydantic settings — no code changes needed in the tracing module.
- One-line change per script (3 scripts total) — minimal blast radius.
- Works identically locally and on GKE — the env var is the same mechanism in both environments.

### Alternatives Considered
1. **Pass project_name parameter to register_tracing()**: Rejected — requires API change to `register_tracing()`, affects all callers. The env var approach is zero-touch for the tracing module.
2. **Separate tracing config file for eval**: Rejected — over-engineered, adds config file proliferation.
3. **Makefile-level env var injection**: Rejected — only works when running via Makefile, not when scripts are run directly or from CI/CD.

---

## R-3: Online Eval Data Extraction from Graph State

### Decision
Extract `RAGSample` from the completed graph state in the query handler. Use `final_state["messages"]` to find ToolMessages containing retrieved contexts, and the final AIMessage for the answer.

### Rationale
- `final_state` contains the complete execution state after `graph.ainvoke()` returns.
- `ToolMessages` in the message list contain the retrieved contexts from domain search tools.
- The answer is already extracted as a string variable (`answer`) by the time we reach the insertion point.
- The span ID is already captured via `get_current_span_id()` for trace correlation.
- `RAGSample` accepts exactly these fields: `question`, `answer`, `retrieved_contexts`, `source_span_id`.

### Alternatives Considered
1. **Fetch contexts from Phoenix after the fact**: Rejected — adds latency and network call; the data is already in memory.
2. **Extract from SourceInfo objects**: Partial — `SourceInfo` may not include full content (depends on `include_sources` flag). ToolMessages are more reliable.
3. **Add a dedicated extraction node to the graph**: Rejected — over-engineered; the query handler already has all necessary data.

---

## R-4: Per-Trace Metadata Attribute Namespace

### Decision
Use the `retrieval_agent.` namespace prefix for custom attributes, consistent with existing `add_node_attributes()` helper. Specific attribute names:

| Attribute | Value | Set In |
|-----------|-------|--------|
| `retrieval_agent.model.generation` | Full model string (e.g., `vertex_ai/gemini-2.5-flash`) | agent node |
| `retrieval_agent.model.temperature` | Float | agent node |
| `retrieval_agent.model.max_tokens` | Integer | agent node |
| `retrieval_agent.feature.reflection_enabled` | Boolean | graph compilation |
| `retrieval_agent.feature.max_tool_rounds` | Integer | graph compilation |
| `retrieval_agent.config.prompt_hash` | SHA-256 prefix (8 chars) of system prompt | graph invocation |
| `retrieval_agent.config.settings_hash` | SHA-256 prefix (8 chars) of key settings | graph invocation |
| `retrieval_agent.execution.tool_sequence` | JSON array string (e.g., `["legal_search","sql_search"]`) | finalize node |
| `retrieval_agent.execution.tool_rounds` | Integer | finalize node |
| `retrieval_agent.execution.confidence` | String ("high"/"medium"/"low") | finalize node |

### Rationale
- `retrieval_agent.` prefix is already established in `add_node_attributes()` (attributes.py).
- Phoenix indexes all span attributes and makes them filterable — no Phoenix configuration needed.
- JSON string for tool_sequence is the simplest format that Phoenix can display and filter.
- SHA-256 prefix (8 chars) provides enough uniqueness for config change detection while keeping attribute values short.

### Alternatives Considered
1. **OpenInference semantic conventions**: Only cover standard LLM attributes (input/output); no conventions for feature flags or config hashes. Custom namespace is appropriate.
2. **Flat attributes without namespace**: Rejected — risk of collision with auto-instrumented attributes.
3. **Nested JSON metadata blob**: Rejected — Phoenix can't filter individual fields within a JSON blob. Flat attributes are more queryable.

---

## R-5: Tool Failure Structured Error Attributes

### Decision
Extend the existing `ToolOutputMeta` dict in `tool_node.py` to include structured error attributes set as span attributes on tool execution spans.

### Rationale
- `tool_node.py` already extracts `error_detail` and `status` in `_build_tool_output_meta()` (lines 334-393).
- The existing `ToolOutputMeta` includes: `status` ("error"/"empty"/"success"), `error_detail` (truncated to 400 chars), `has_errors` (boolean).
- Adding span attributes from this existing data requires minimal code — call `add_node_attributes()` with the meta fields.
- No new error parsing logic needed — just surface what's already computed.

### Alternatives Considered
1. **Custom exception types with OTEL status**: Rejected — tool errors are already caught and converted to ToolMessages (graceful degradation). OTEL error status would over-signal.
2. **Separate error tracking service**: Rejected — Phoenix already captures span attributes; no need for another system.

---

## R-6: Golden Dataset Format and Loading

### Decision
JSONL format with one `RAGSample`-compatible object per line. Fields: `question` (required), `expected_tool_path` (required), `reference_answer` (optional), `tags` (optional), `version` (required).

### Rationale
- JSONL is already the standard format in the project (evaluation pipeline uses it for silver/gold datasets).
- Compatible with `RAGSample` model — can be loaded and validated with Pydantic.
- GCS upload/download is straightforward with `google-cloud-storage` (already available via evaluation pipeline dependencies).
- Phoenix dataset upload is supported via `phoenix_client.datasets.upload()`.

### Alternatives Considered
1. **CSV format**: Rejected — doesn't handle nested fields (tags array) cleanly.
2. **YAML format**: Rejected — less standard for datasets, harder to stream/append.
3. **SQLite database**: Rejected — over-engineered for ~15-50 test cases.
4. **Phoenix Datasets as source of truth**: Rejected — GCS is more portable and version-controllable. Phoenix is a secondary destination for interactive use.

---

## R-7: Quality Gate CI/CD Integration

### Decision
Add `make acceptance` target that wraps `scripts/run_agentic_acceptance.py`. Wire into `.ci/deploy.yml` as a post-deploy verification step. The existing script already implements all three gates (golden pass ratio, p95 latency, confidence coverage) with configurable thresholds.

### Rationale
- `run_agentic_acceptance.py` is fully functional — implements health preflight, golden suite execution, latency measurement, and confidence probing.
- Thresholds are already configurable via `configs/evaluation.yaml` → `acceptance_gates:` section.
- The script returns exit code 0 (pass) or 1 (fail) — standard CI/CD convention.
- `make acceptance` provides a convenient local entry point matching existing Makefile patterns (`make golden-suite`, `make eval-full`).

### Alternatives Considered
1. **Custom CI/CD script**: Rejected — the existing Python script already does everything needed.
2. **GitHub Actions / Azure DevOps task**: The existing script is the implementation; the CI/CD integration is just a `run` step that calls `make acceptance` or the script directly.
