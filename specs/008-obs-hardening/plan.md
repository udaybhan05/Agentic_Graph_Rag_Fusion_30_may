# Implementation Plan: Observability Platform Hardening

**Branch**: `008-obs-hardening` | **Date**: 2026-04-08 | **Spec**: [spec.md](spec.md)
**Input**: Feature specification from `/specs/008-obs-hardening/spec.md`

---

## Summary

Harden the evaluation and observability stack by: fixing broken Phoenix client construction and annotation APIs; promoting latency/token/confidence KPIs from custom events to filterable span attributes; centralising Phoenix URL normalization and context extraction; enforcing CI golden suite gates; and eliminating dead exports and a broken model default.

26 functional requirements across 9 user stories. All spec clarifications are resolved — no open questions.

---

## Technical Context

**Language/Version**: Python 3.13+
**Primary Dependencies**: LangGraph 1.0+, LiteLLM 1.50+, FastAPI 0.115+, Arize Phoenix 12.0+, RAGAS, structlog 24.0+, Pydantic BaseSettings
**Storage**: No new storage; spans written to existing Phoenix instance
**Testing**: pytest (unit tests under `tests/unit/`; integration under `tests/integration/`)
**Target Platform**: Linux server (Docker)
**Performance Goals**: Zero regression on finalize node latency; online eval remains fire-and-forget
**Constraints**: Backward-compatible changes within same branch; no new Python packages unless absolutely required
**Scale/Scope**: ~26 FRs across 11 source files + 2 scripts + 2 new utility files + 6 new test files; medium-complexity refactor

---

## Constitution Check

The project constitution file is a template with placeholder text — no project-specific principles have been ratified. Applying default software-engineering gates:

| Gate | Status | Notes |
|------|--------|-------|
| No new files without clear integration need | ✅ | Only `evaluation/context_utils.py` is net-new (required by both online and batch paths) |
| Tests accompany new behavior | ✅ | Unit tests required per FR-012, FR-014, FR-015, FR-016, US-8 |
| No dead code introduced | ✅ | FRs 005/018 explicitly remove dead exports |
| Backward compatibility within branch | ✅ | All breaking changes (FR-003 `trace_id→span_id`) are internal to the module |
| Single source of truth | ✅ | FR-002 URL utility, FR-024 evaluator config consolidation |

No gate violations.

---

## Project Structure

### Documentation (this feature)

```text
specs/008-obs-hardening/
├── plan.md              # This file
├── research.md          # Phase 0 output
├── data-model.md        # Phase 1 output
├── quickstart.md        # Phase 1 output
├── contracts/           # Phase 1 output
└── tasks.md             # Phase 2 output (/speckit.tasks — NOT created here)
```

### Source Code (repository root)

```text
src/retrieval_agent/
├── observability/
│   ├── __init__.py             # Remove extract_orchestrator_attrs, extract_retrieve_attrs,
│   │                           #   extract_fuse_attrs from imports + __all__ (FR-005)
│   ├── client.py               # No changes
│   ├── decorators.py           # Remove 3 dead extractors (FR-005)
│   │                           # Fix using_session / using_user noop to support sync with (FR-020)
│   ├── scoring.py              # Fix Client(endpoint→base_url) (FR-001)
│   │                           # Rename log_evaluation trace_id→span_id (FR-003)
│   │                           # Fix get_annotations to use correct Phoenix API (FR-004)
│   │                           # Replace inline URL normalization with shared util (FR-002)
│   └── url_utils.py            # NEW shared URL normalization utility (FR-002)
│
├── graph/nodes/
│   ├── agent.py                # Add feature.model_driven_planner_enabled attr (FR-010)
│   │                           # Record llm_timeout_occurred in state (FR-026)
│   └── finalize.py             # Write latency/tokens as span attrs, remove adispatch (FR-006/007)
│                               # Write confidence_score float attr (FR-008)
│                               # Read model_override from configurable (FR-009)
│                               # Fix prompt_hash to use actual content (FR-011)
│                               # Write tool_error_count attr (FR-025)
│                               # Write llm_timeout_occurred attr (FR-026)
│
├── graph/
│   └── state.py                # Add llm_timeout_occurred: bool field (FR-026)
│
├── evaluation/
│   ├── context_utils.py        # NEW: shared text extraction from tool outputs (FR-012)
│   ├── trace_fetcher.py        # Fix _get_client lock order (FR-019)
│   │                           # Fix health-check filter to exact match (FR-014)
│   │                           # Replace inline extraction with context_utils (FR-012)
│   │                           # Replace inline URL normalization with shared util (FR-002)
│   ├── online.py               # Use context_utils for text extraction (FR-012)
│   │                           # Wrap log_results_batch in suppress_tracing (FR-013)
│   │                           # Read evaluators from EvalSettings.metrics (FR-024)
│   │                           # Cache factory instances at module level (FR-021)
│   │                           # Catch/log exceptions from unreachable Phoenix (FR-022)
│   ├── config.py               # Fix ModelsConfig.generation default (FR-017)
│   │                           # Add eval_project_name to EvalSettings (FR-023)
│
├── observability/
│   └── client.py               # Add project_name: str | None = None kwarg to
│                               #   register_tracing(); override config.project_name
│                               #   when provided (FR-023)
│   ├── result_logger.py        # Replace inline URL normalization with shared util (FR-002)
│   └── __init__.py             # workflow_state already exported; ensure it stays (FR-018)
│
└── core/config.py              # Remove phoenix_evaluators + ragas_metrics from
                                #   OnlineEvalConfig (FR-024)

scripts/
├── golden_query_suite.py       # Add expected_tool_path to SuiteCase (FR-016)
│                               # Fix _eval_lra to allow empty sources for direct path (FR-016)
│                               # Add AcceptanceGatesConfig enforcement in main() (FR-015)
│                               # Call register_tracing() with EvalSettings.eval_project_name (FR-023)
└── run_batch_evaluation.py     # Call register_tracing() with EvalSettings.eval_project_name (FR-023)

tests/
├── unit/
│   ├── test_url_utils.py       # URL normalization edge cases (US-8)
│   ├── test_context_utils.py   # Context extraction (FR-012)
│   ├── test_health_filter.py   # Exact-match filter (FR-014)
│   ├── test_golden_gates.py    # AcceptanceGatesConfig enforcement (FR-015)
│   ├── test_eval_lra_direct.py # Direct-path evaluation (FR-016)
│   └── test_scoring.py        # log_evaluation span_id rename (FR-003)
```

**Structure Decision**: Single project. All changes are within `src/retrieval_agent/` and `scripts/`. Two new source files: `observability/url_utils.py` (Decision 1) and `evaluation/context_utils.py` (Decision — see Phase 0 research).

---

## Complexity Tracking

No constitution violations requiring justification.

---

## Phase 0: Research

*All clarifications were resolved in the spec. The following documents findings from codebase analysis performed during planning.*

### Research Findings

**Decision 1 — URL normalization utility location**
- **Decision**: `src/retrieval_agent/observability/url_utils.py`
- **Rationale**: Three of the four consumers are in the observability/evaluation layer; `scoring.py` (observability) and `trace_fetcher.py` / `result_logger.py` (evaluation) all import from observability already. Placing it in observability avoids a circular import while remaining discoverable.
- **Alternatives considered**: `retrieval_agent/core/utils.py` — would work but core is a shared layer and URL handling is observability-specific.

**Decision 2 — `using_session` / `using_user` noop fix (FR-020)**
- **Decision**: Replace `@asynccontextmanager` noop with a class implementing both `__enter__`/`__exit__` and `__aenter__`/`__aexit__`.
- **Rationale**: Current noop returns an async-only context manager; callers that use `with using_session(...)` (sync) will get `AttributeError: __enter__`. A dual-protocol class is the minimal fix with no external dependency.
- **Alternatives considered**: Return `contextlib.nullcontext()` — works for sync but not async; `contextlib.AsyncExitStack` — overkill.

**Decision 3 — `llm_timeout_occurred` state field (FR-026)**
- **Decision**: Add `llm_timeout_occurred: bool` to `RetrievalState` with a `bool_or_reducer` (last write wins). Agent node sets `True` on `TimeoutError`; finalize reads it.
- **Rationale**: State is the correct data-passing mechanism in LangGraph; no new inter-node coupling needed.
- **Alternatives considered**: Passing via `errors` list string search — fragile, substring-dependent.

**Decision 4 — `tool_error_count` source of truth (FR-025)**
- **Decision**: Finalize node counts tool errors by scanning `ToolMessage` results in `state["messages"]` for status `"error"`. No new state field needed.
- **Rationale**: LangChain `ToolMessage` has a `status` field set by the tool node. Data is already present in messages.
- **Alternatives considered**: New `tool_errors: int` state field — unnecessary overhead when messages already carry this.

**Decision 5 — `prompt_hash` fix (FR-011)**
- **Decision**: In finalize node, call `_build_system_prompt(state, tools=[], registry=registry, planner_guidance="")` to render the actual system prompt content, then hash that string.
- **Rationale**: The prompt content is deterministic given state. Finalize already imports `_build_system_prompt` indirectly; it can be imported directly.
- **Alternatives considered**: Pass rendered prompt through state — unnecessary state bloat for a monitoring value.

**Decision 6 — `model_override` in finalize (FR-009)**
- **Decision**: Read `config.get("configurable", {}).get("model_override")` in finalize node; if present, use it for both `model_id` in `ExecutionMeta` and `settings_key` for `settings_hash`.
- **Rationale**: Matches the pattern already used in `agent_node`.
- **Alternatives considered**: Pass effective model through state — adds state coupling for a value that's already in config.

**Decision 7 — Online eval evaluator config (FR-024)**
- **Decision**: `run_online_evaluation` signature gains a **required** `eval_settings: EvalSettings` keyword argument; reads `eval_settings.metrics.phoenix` and `eval_settings.metrics.ragas` instead of `config.phoenix_evaluators`/`config.ragas_metrics`. Callers that omit it get `TypeError`, preventing silent no-op evaluation. `query.py:318` (the only call site) passes `eval_settings=get_eval_settings()` and drops the now-unused `"retrieval-agent"` positional arg.
- **Rationale**: Required parameter prevents silent misconfiguration. The function remains unit-testable by passing a constructed `EvalSettings` instance.
- **Alternatives considered**: Optional (`EvalSettings | None = None`) — safe backward compat but risks callers forgetting to pass settings and running eval against empty lists with no error.

**Decision 8 — Factory caching (FR-021)**
- **Decision**: Cache `_evaluator_factory` and `_metric_factory` at module level in `online.py`; initialize lazily on first use via `functools.cache` or manual `_ONCE` pattern.
- **Rationale**: Module-level singletons are the simplest caching pattern; avoids class overhead.
- **Alternatives considered**: LRU cache keyed on model string — unnecessary complexity since model is fixed per deployment.

**Decision 9 — `_eval_lra` + `SuiteCase` for direct path (FR-016)**
- **Decision**: Add `expected_tool_path: str = "domain"` field to `SuiteCase` (dataclass default). `_eval_lra` receives the case and skips the sources check when `expected_tool_path == "direct"`. All existing LRA cases use default `"domain"`.
- **Rationale**: Minimal change; no schema migration; backward compatible.
- **Alternatives considered**: Separate evaluator callable per path — duplicates logic.

**Decision 10 — `workflow_state.py` disposition (FR-018)**
- **Decision**: **Keep**. Live references found in `scripts/eval_full.py`, `tests/unit/test_workflow_state.py`, and `evaluation/__init__.py`. Add to CLAUDE.md file map.
- **Alternatives considered**: Deletion — not safe; references exist.

---

## Phase 1: Design & Contracts

### Data Model

See [data-model.md](data-model.md) for full entity definitions.

**New entities**:
- `NormalizedUrl` — output of `url_utils.strip_otlp_path(url: str) -> str` (no class, just a typed function)
- `ExtractedContexts` — alias for `list[str]` returned by `context_utils.extract_contexts(tool_output: str) -> list[str]`

**Modified entities**:
- `RetrievalState` — new field `llm_timeout_occurred: bool = False`
- `EvalSettings` — new field `eval_project_name: str = "retrieval-agent-eval"`
- `OnlineEvalConfig` — remove `phoenix_evaluators` and `ragas_metrics` fields
- `SuiteCase` — new field `expected_tool_path: str = "domain"`
- `ModelsConfig.generation` default — `["vertex_ai/gemini-2.5-flash", "vertex_ai/gemini-2.5-pro"]` (remove `"gpt-5.2"`)

**Modified span attributes** (finalize node):

| Attribute | Type | Change |
|-----------|------|--------|
| `retrieval_agent.execution.total_latency_ms` | int | NEW (was custom event) |
| `retrieval_agent.execution.retrieval_latency_ms` | int | NEW (was custom event) |
| `retrieval_agent.execution.generation_latency_ms` | int | NEW (was custom event) |
| `retrieval_agent.execution.input_tokens` | int | NEW (was custom event) |
| `retrieval_agent.execution.output_tokens` | int | NEW (was custom event) |
| `retrieval_agent.execution.confidence_score` | float | NEW |
| `retrieval_agent.execution.tool_error_count` | int | NEW |
| `retrieval_agent.execution.llm_timeout_occurred` | bool | NEW |
| `retrieval_agent.config.prompt_hash` | str | FIX (hashes literal, not content) |
| `retrieval_agent.config.settings_hash` | str | FIX (respects model_override) |

**Modified span attributes** (agent node):

| Attribute | Type | Change |
|-----------|------|--------|
| `retrieval_agent.feature.model_driven_planner_enabled` | bool | NEW |

### API Contracts

No new HTTP endpoints. See [contracts/](contracts/) for internal function contracts.

### Quickstart

See [quickstart.md](quickstart.md) for developer notes on running tests and verifying the changes.

---

## Implementation Order

The 26 FRs are logically grouped into 7 batches that can be executed in order with safe checkpoints:

### Batch A — Foundation utilities (no downstream deps)
1. `observability/url_utils.py` — `strip_otlp_path()` utility + unit tests (FR-002)
2. `evaluation/context_utils.py` — `extract_contexts()` utility + unit tests (FR-012)

### Batch B — Critical Phoenix client fixes
3. `observability/scoring.py` — Fix `Client(endpoint→base_url)` (FR-001)
4. `observability/scoring.py` — Rename `log_evaluation(trace_id→span_id)` (FR-003)
5. `observability/scoring.py` — Fix `get_annotations` API (FR-004)
6. `observability/scoring.py` — Use `url_utils.strip_otlp_path()` (FR-002)
7. `evaluation/trace_fetcher.py` — Use `url_utils.strip_otlp_path()` (FR-002)
8. `evaluation/result_logger.py` — Use `url_utils.strip_otlp_path()` (FR-002)

### Batch C — KPI span attributes (finalize + agent nodes)
9. `graph/state.py` — Add `llm_timeout_occurred: bool` (FR-026 prep)
10. `graph/nodes/agent.py` — Emit `feature.model_driven_planner_enabled` (FR-010); record `llm_timeout_occurred: True` on timeout (FR-026)
11. `graph/nodes/finalize.py` — Latency/token attrs + remove custom events (FR-006/007)
12. `graph/nodes/finalize.py` — Confidence score float attr (FR-008)
13. `graph/nodes/finalize.py` — model_override in model_id + settings_hash (FR-009)
14. `graph/nodes/finalize.py` — prompt_hash from actual prompt content (FR-011)
15. `graph/nodes/finalize.py` — tool_error_count attr (FR-025)
16. `graph/nodes/finalize.py` — llm_timeout_occurred attr (FR-026)

### Batch D — Evaluation consistency fixes
17. `evaluation/trace_fetcher.py` — Fix lock order in `_get_client` (FR-019)
18. `evaluation/trace_fetcher.py` — Fix health-check filter to exact match (FR-014)
19. `evaluation/trace_fetcher.py` — Use `context_utils.extract_contexts()` (FR-012)
20. `evaluation/online.py` — Use `context_utils.extract_contexts()` (FR-012)
21. `evaluation/online.py` — Wrap `log_results_batch` in `suppress_tracing` (FR-013)
22. `evaluation/online.py` — Read evaluators from `EvalSettings.metrics` (FR-024)
23. `evaluation/online.py` — Cache factory instances at module level (FR-021)
24. `core/config.py` — Remove `phoenix_evaluators`/`ragas_metrics` from `OnlineEvalConfig` (FR-024)

### Batch E — Config + dead code cleanup
25. `evaluation/config.py` — Fix `ModelsConfig.generation` default (FR-017)
26. `evaluation/config.py` — Add `eval_project_name` field to `EvalSettings` (FR-023)
26b. `observability/client.py` — Add `project_name: str | None = None` kwarg to `register_tracing()` (FR-023) **— must precede Batch F steps 32/33**
27. `observability/decorators.py` — Remove 3 dead extractor functions (FR-005)
28. `observability/__init__.py` — Remove 3 dead exports (FR-005)
29. `observability/decorators.py` — Fix `using_session`/`using_user` noop for sync (FR-020)

### Batch F — Golden suite + CI gates
30. `scripts/golden_query_suite.py` — Add `expected_tool_path` to `SuiteCase`; fix `_eval_lra` (FR-016)
31. `scripts/golden_query_suite.py` — AcceptanceGatesConfig enforcement (FR-015)
32. `scripts/golden_query_suite.py` — Call `register_tracing()` with `eval_project_name` (FR-023)
33. `scripts/run_batch_evaluation.py` — Call `register_tracing()` with `eval_project_name` (FR-023)

### Batch G — CLAUDE.md + workflow_state documentation
34. `CLAUDE.md` — Add `workflow_state.py` to file map (FR-018)

---

## Test Strategy

| Test file | Covers | Type |
|-----------|--------|------|
| `tests/unit/test_url_utils.py` | `strip_otlp_path()` — 5 edge cases | Unit |
| `tests/unit/test_context_utils.py` | `extract_contexts()` — flat list, nested JSON, empty | Unit |
| `tests/unit/test_health_filter.py` | Exact-match filter — "health insurance" passes, "ping" blocked | Unit |
| `tests/unit/test_golden_gates.py` | Gate enforcement logic — pass/fail/latency scenarios | Unit |
| `tests/unit/test_eval_lra_direct.py` | `_eval_lra` with direct/domain expected_tool_path | Unit |
| `tests/unit/test_scoring.py` | `log_evaluation` with `span_id` parameter | Unit |
| Existing `test_workflow_state.py` | No changes needed; must stay passing | Unit |
