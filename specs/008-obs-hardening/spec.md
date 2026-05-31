# Feature Specification: Observability Platform Hardening

**Feature Branch**: `008-obs-hardening`
**Created**: 2026-04-08
**Status**: Draft

---

## User Scenarios & Testing *(mandatory)*

### User Story 1 — Evaluation Scores Reliably Reach Phoenix (Priority: P1)

An ML engineer runs the batch evaluation pipeline after a model deployment. They open Phoenix to review hallucination, QA, and faithfulness scores. Today the annotation writes silently fail because the annotation client is constructed with the wrong parameter and calls methods that do not exist on the Phoenix client. After hardening, every score is visible in Phoenix without manual intervention.

**Why this priority**: The entire evaluation platform is useless if scores cannot be written to Phoenix. This is a blocker for every downstream quality workflow.

**Independent Test**: Run `scripts/run_batch_evaluation.py` against a Phoenix instance with at least five recent traces. After the run, query Phoenix for span annotations and verify all five metric types appear attached to the correct spans (not trace IDs).

**Acceptance Scenarios**:

1. **Given** a batch evaluation run completes, **When** an engineer queries Phoenix for span annotations, **Then** all five metric types appear with correct scores attached to span IDs (not trace IDs).
2. **Given** the Phoenix endpoint is configured as an OTLP URL ending in `/v1/traces`, **When** any evaluation component constructs the Phoenix client, **Then** the base URL is derived correctly and the client connects without falling back to localhost.
3. **Given** `log_evaluation` is called with a `span_id` argument, **When** the annotation is written, **Then** it is attached to that specific span — the function signature uses `span_id`, not `trace_id`, and callers are responsible for providing the correct span ID.

---

### User Story 2 — Latency, Tokens, Confidence, and Error Signals Are Filterable in Phoenix (Priority: P1)

An SRE wants to find traces where total latency exceeded 10 seconds and confidence was low. An ML engineer wants to identify traces where a tool failed or the LLM timed out. Currently these values exist only as custom events or are only logged — invisible to Phoenix span filter tools. After hardening, all key KPIs and error signals are stored as span attributes on the finalize span, enabling p50/p95 queries, confidence-based triage, and failure detection.

**Why this priority**: Without filterable span attributes, the observability platform cannot fulfill its core purpose of performance monitoring and quality triage.

**Independent Test**: Submit a query, then open Phoenix and filter using `retrieval_agent.execution.total_latency_ms`, `retrieval_agent.execution.total_tokens`, `retrieval_agent.execution.confidence_score`, `retrieval_agent.execution.tool_error_count`, and `retrieval_agent.execution.llm_timeout_occurred`. All five must be present with correct values.

**Acceptance Scenarios**:

1. **Given** a query is processed, **When** the finalize node completes, **Then** `total_latency_ms`, `retrieval_latency_ms`, `generation_latency_ms`, `input_tokens`, `output_tokens`, and `confidence_score` (float) are all set as span attributes.
2. **Given** a model comparison run uses a `model_override`, **When** the finalize node records the model identifier and settings hash, **Then** both reflect the model that actually executed, not the YAML default.
3. **Given** the agent node runs with model-driven planner enabled, **When** span attributes are written, **Then** `retrieval_agent.feature.model_driven_planner_enabled` is present as a boolean.
4. **Given** the system prompt content changes between deployments, **When** a new trace is produced, **Then** `retrieval_agent.config.prompt_hash` changes to reflect the new content.
5. **Given** one or more tool calls result in an error status, **When** the finalize node completes, **Then** `retrieval_agent.execution.tool_error_count` reflects the number of failed tools; when no tools are called or all succeed, the value is `0`.
6. **Given** the agent LLM call times out during a request, **When** the finalize node completes, **Then** `retrieval_agent.execution.llm_timeout_occurred` is `True`; for all other requests it is `False`.

---

### User Story 3 — Online and Batch Evaluation Produce Comparable Scores (Priority: P2)

A developer notices faithfulness scores from online evaluation are consistently lower than batch for the same queries. The root cause is that online eval passes raw serialized JSON as retrieved context while batch eval passes clean text. After hardening, both paths extract context identically so scores are directly comparable.

**Why this priority**: Score inconsistency undermines trust in evaluation data and makes online scores useless as an early-warning signal.

**Independent Test**: Run the same query through the live endpoint and through batch eval using the resulting trace. Both faithfulness scores must be within +/-10%.

**Acceptance Scenarios**:

1. **Given** a query with retrieved results is evaluated online, **When** the faithfulness metric receives context, **Then** it is clean prose text, not a serialized JSON string.
2. **Given** a query is evaluated both online and in batch, **When** scores are compared, **Then** the context inputs to the faithfulness metric are identical for both paths.
3. **Given** `evaluation.yaml` defines the evaluator lists under `metrics.phoenix` and `metrics.ragas`, **When** online evaluation runs, **Then** it uses exactly those lists — not a separate `ONLINE_EVAL__PHOENIX_EVALUATORS` or `ONLINE_EVAL__RAGAS_METRICS` override.

---

### User Story 4 — Production Phoenix Traces Are Free of Eval Infrastructure Noise (Priority: P2)

A developer opens the production Phoenix project to investigate a slow trace. Currently `log_results_batch` spans from the online evaluator appear mixed with agent traces. After hardening, all evaluation infrastructure spans route exclusively to the evaluation project.

**Why this priority**: Contaminated production traces impair investigation and make the trace count misleading.

**Independent Test**: Submit several queries triggering online evaluation. Verify the production Phoenix project contains zero spans named `log_results_batch`.

**Acceptance Scenarios**:

1. **Given** online evaluation runs after a query, **When** `ResultLogger.log_results_batch` executes, **Then** no span from that call appears in the production Phoenix project.
2. **Given** trace suppression wraps the evaluator LLM calls, **When** `log_results_batch` executes immediately after, **Then** its spans are also suppressed from the production project.
3. **Given** `run_batch_evaluation.py` or `golden_query_suite.py` is executed, **When** spans are emitted, **Then** they appear in the `retrieval-agent-eval` Phoenix project and zero of them appear in the production `retrieval-agent` project.

---

### User Story 5 — Health Check Filter Does Not Block Legitimate Queries (Priority: P2)

A user asks "What health insurance benefits are available?" and it is excluded from evaluation because the filter matches the substring "health". After hardening, the filter uses whole-word or structural matching.

**Why this priority**: False negatives in evaluation coverage produce misleading quality metrics and hide regressions.

**Independent Test**: Submit "What health insurance benefits are available?" and confirm it appears in the next batch evaluation run. Submit "ping" and confirm it is correctly filtered.

**Acceptance Scenarios**:

1. **Given** a question contains "health" as part of a natural-language phrase, **When** the health check filter runs, **Then** the question is not excluded from evaluation.
2. **Given** a question is exactly "ping" or "healthcheck", **When** the filter runs, **Then** it is correctly excluded as a system probe.

---

### User Story 6 — CI Golden Suite Enforces Quality Gates (Priority: P2)

The `AcceptanceGatesConfig` defines pass ratio, latency, and confidence thresholds but the golden suite script ignores all three. After hardening, the script reads and enforces these gates, failing CI with a specific message when any gate is violated.

**Why this priority**: Unenforced gates mean CI cannot catch latency regressions or confidence degradation.

**Independent Test**: Set `golden_pass_ratio_min` to 1.0 and introduce a known-failing query. Verify the suite exits non-zero with a message identifying the pass-ratio gate.

**Acceptance Scenarios**:

1. **Given** the suite completes and observed pass ratio is below `golden_pass_ratio_min`, **When** gate check runs, **Then** exit is non-zero with the gate name in the message.
2. **Given** p95 latency exceeds `lra_p95_latency_ms_max`, **When** gate check runs, **Then** exit is non-zero with the latency gate identified.
3. **Given** all thresholds are met, **When** gate check runs, **Then** exit is zero.

---

### User Story 7 — Direct-Response LRA Queries Pass the Golden Suite (Priority: P2)

LRA golden queries requiring no retrieval currently fail `_eval_lra` because it checks for non-empty sources. After hardening, the evaluator checks answer quality and the expected tool path determines whether empty sources are acceptable.

**Why this priority**: False CI failures from valid direct-response queries erode confidence in the golden suite.

**Independent Test**: Add a golden entry marked as `direct` tool path with a valid answer and no sources. Run the suite and confirm it passes.

**Acceptance Scenarios**:

1. **Given** a golden entry has `direct` tool path and a correct answer, **When** `_eval_lra` evaluates it, **Then** it passes even with empty sources.
2. **Given** a golden entry has `domain` or `sql` tool path and empty sources, **When** evaluated, **Then** it correctly fails.

---

### User Story 8 — Phoenix URL Normalization Is Centralized (Priority: P3)

Four different components each implement their own URL normalization, with one that could corrupt certain URLs. After hardening, a single shared utility handles this conversion and all components call it.

**Why this priority**: URL corruption is a silent failure. Centralising eliminates the risk.

**Independent Test**: Call the shared utility with edge-case inputs (no path, `v1/traces` mid-path, already normalized) and verify correct output.

**Acceptance Scenarios**:

1. **Given** an OTLP URL ending in `/v1/traces`, **When** the utility runs, **Then** it returns the URL with exactly that suffix removed.
2. **Given** a URL that does not end in `/v1/traces`, **When** the utility runs, **Then** it returns the URL unchanged.
3. **Given** a URL with no path component (e.g., `http://phoenix:6006`), **When** the utility runs, **Then** it returns the URL unchanged — it is already a valid base URL.
4. **Given** all four components that previously had independent implementations, **When** they derive a Phoenix base URL, **Then** they all call the shared utility.

---

### User Story 9 — Dead Code and Broken Defaults Are Removed (Priority: P3)

Three exported attribute extractors reference state fields from the old graph architecture. `ModelsConfig.generation` contains a non-existent model identifier. After hardening, dead exports are removed and the broken default is replaced.

**Why this priority**: Dead exports mislead contributors; the broken default causes silent failures in model comparison runs.

**Independent Test**: A model comparison run using default config must not fail with a model-not-found error. The three dead extractors must not appear in the observability package exports.

**Acceptance Scenarios**:

1. **Given** `ModelsConfig` is loaded with default values, **When** a model comparison run starts, **Then** both model identifiers are valid and resolvable by the LLM router.
2. **Given** `observability/__init__.py` is imported, **When** exports are inspected, **Then** `extract_orchestrator_attrs`, `extract_retrieve_attrs`, and `extract_fuse_attrs` are absent.

---

### Edge Cases

- **Resolved**: If the Phoenix endpoint is unreachable during online evaluation, the exception is caught and logged at WARNING; the agent response is unaffected (see FR-022).
- **Resolved**: A URL with no path component (e.g., `http://phoenix:6006`) is returned unchanged by the URL utility — it has no OTLP suffix to strip and is already a valid base URL (see FR-002, US-8 SC-3).
- **Resolved**: If `TraceFetcher._get_client()` is called concurrently before the client is initialized, no lock timeout is used — the lock is non-blocking in practice (Phoenix client constructor is local object instantiation with no I/O). FR-019 double-checked locking is sufficient.
- **Resolved**: If a `model_override` references a model not available to the current provider, FR-009 records the override value as-is in span attributes with no finalize-level validation; the LLM call failure surfaces upstream through normal error paths.
- **Resolved**: If `workflow_state.py` is referenced elsewhere, it is kept and documented (added to CLAUDE.md file map and `evaluation/__init__.py` exports); if no live references exist it is deleted. See FR-018.

---

## Requirements *(mandatory)*

### Functional Requirements

**Critical Bug Fixes**

- **FR-001**: The Phoenix annotation client MUST be constructed using the correct SDK parameter (`base_url`) so annotation writes succeed without falling back to localhost.
- **FR-002**: All evaluation components that derive a Phoenix base URL from an OTLP endpoint MUST use a single shared utility function rather than independent implementations.
- **FR-003**: `log_evaluation` MUST accept a `span_id` parameter (renamed from `trace_id`); callers MUST supply a span ID — the function MUST NOT accept or silently coerce trace IDs.
- **FR-004**: The annotation read path MUST use the correct Phoenix client API for retrieving span annotations.
- **FR-005**: The three attribute extractor functions referencing non-existent state fields (`extract_orchestrator_attrs`, `extract_retrieve_attrs`, `extract_fuse_attrs`) MUST be removed from the codebase and from all public exports.

**KPI Observability**

- **FR-006**: The finalize node MUST write `total_latency_ms`, `retrieval_latency_ms`, and `generation_latency_ms` as span attributes; the corresponding `adispatch_custom_event` calls for these values MUST be removed.
- **FR-007**: The finalize node MUST write aggregated `input_tokens` and `output_tokens` as span attributes; the corresponding `adispatch_custom_event` calls for these values MUST be removed.
- **FR-008**: The finalize node MUST write `confidence_score` as a numeric float span attribute alongside the existing confidence label string.
- **FR-009**: When `model_override` is active, the finalize node MUST record the effective model in both the model identifier attribute and the settings hash, not the YAML default.
- **FR-010**: The agent node MUST emit `retrieval_agent.feature.model_driven_planner_enabled` as a boolean span attribute.
- **FR-011**: `retrieval_agent.config.prompt_hash` MUST be computed from the actual rendered system prompt content, not the literal string `"rag_system_prompt"`.
- **FR-025**: The finalize node MUST write `execution.tool_error_count` as an integer span attribute equal to the number of tool calls whose status was `"error"` during the request. When no tools were called or all succeeded, the value MUST be `0`.
- **FR-026**: When the agent LLM call raises a `TimeoutError`, the agent node MUST record `llm_timeout_occurred: True` in the graph state. The finalize node MUST write this value as a boolean span attribute `execution.llm_timeout_occurred`; it MUST default to `False` when no timeout occurred.

**Evaluation Consistency**

- **FR-012**: Online evaluation MUST extract retrieved context using the same text-extraction logic as batch evaluation, producing clean prose strings rather than raw serialized JSON. The extraction logic MUST live in `evaluation/context_utils.py` as a standalone utility imported by both `TraceFetcher` (batch path) and `online.py` (online path). The utility MUST return `list[str]` — one string per retrieved document — so callers can pass the result directly to RAGAS `faithfulness` and Phoenix evaluators without transformation; empty retrieval is represented as `[]`.
- **FR-024**: `online.py` MUST read its evaluator list (`phoenix_evaluators`) and metric list (`ragas_metrics`) from `EvalSettings.metrics` (i.e., `evaluation.yaml`) rather than from `OnlineEvalConfig`. The `ONLINE_EVAL__PHOENIX_EVALUATORS` and `ONLINE_EVAL__RAGAS_METRICS` env var fields MUST be removed from `OnlineEvalConfig`; `evaluation.yaml` becomes the single source of truth for evaluator configuration across both paths.
- **FR-013**: `ResultLogger.log_results_batch` in online evaluation MUST execute under trace suppression so its spans do not appear in the production Phoenix project.
- **FR-014**: The health check filter MUST use case-insensitive exact match against a fixed set of known probe strings (e.g., `{"ping", "healthcheck", "health", "status"}`); substring matching is prohibited. A query is excluded only if its full normalised text exactly matches a member of the probe set.

**CI and Configuration**

- **FR-023**: `EvalSettings` (loaded from `evaluation.yaml`) MUST expose an `eval_project_name` field (default: `retrieval-agent-eval`). `register_tracing()` in `observability/client.py` MUST accept an optional `project_name: str | None = None` keyword argument; when provided it overrides `config.project_name` from main Settings for that call. `run_batch_evaluation.py` and `golden_query_suite.py` MUST each call `register_tracing(project_name=eval_settings.eval_project_name)` before any spans are emitted; the project name MUST NOT be hardcoded in script code. Note: in production CI (`.ci/deploy.yml`) the acceptance gates script calls an already-deployed GKE agent whose `OBSERVABILITY__PROJECT_NAME` is set via Kubernetes deployment manifests (outside this repository); changing the GKE agent's Phoenix project is out of scope for this branch.
- **FR-015**: The golden suite MUST read `AcceptanceGatesConfig` thresholds and exit non-zero with a gate-specific message when any gate is violated; enforcement is unconditional — no opt-in flag required.
- **FR-016**: `_eval_lra` MUST evaluate answer quality independently of whether sources were retrieved; the golden entry expected tool path determines whether empty sources are acceptable.
- **FR-017**: `ModelsConfig.generation` default MUST NOT contain invalid or non-existent model identifiers.
- **FR-018**: `workflow_state.py` MUST NOT remain as an untracked orphan; if it has no live references it MUST be deleted, if it has live references it MUST be added to the file map in CLAUDE.md and exported from `evaluation/__init__.py`.

**Code Quality**

- **FR-019**: `TraceFetcher._get_client()` MUST acquire the client lock before the nil check to prevent multiple client instances under concurrent access.
- **FR-020**: The noop context managers for `using_session()` and `using_user()` MUST support both sync `with` and `async with` usage, matching the interface of `with_trace_context()`.
- **FR-021**: Evaluator and metric factory instances in online evaluation MUST be created once and cached at module level; they MUST NOT be re-instantiated per request to avoid redundant client setup and rate-limit pressure.
- **FR-022**: If the Phoenix endpoint is unreachable or throws a connection error during online evaluation, the exception MUST be caught, logged at WARNING level, and the agent response MUST be unaffected. Online evaluation MUST remain fire-and-forget; its failures MUST NOT propagate to the query response path.

### Key Entities

- **Span Attribute**: A key-value pair attached to an OpenTelemetry span; queryable and filterable in Phoenix. Distinct from custom events, which are not filterable.
- **Span ID**: A 64-bit hex identifier for a single span. The correct target for Phoenix annotations.
- **Trace ID**: A 128-bit hex identifier for the entire trace. NOT the correct target for Phoenix span annotations.
- **Phoenix Base URL**: The scheme+host+port of the Phoenix endpoint, excluding the OTLP path. Used for Phoenix client SDK calls.
- **AcceptanceGate**: A named threshold (pass ratio, latency, confidence coverage) that CI enforces via `AcceptanceGatesConfig`.
- **`eval_project_name`**: Field in `EvalSettings` (from `evaluation.yaml`) that names the Phoenix project for all evaluation infrastructure spans. Default: `retrieval-agent-eval`. Used by both scripts and CI agent startup — single source of truth for eval project routing.
- **Retrieved Context**: Text content extracted from tool results and passed to evaluation metrics. Must be clean prose, not serialized JSON.

---

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: All five evaluation metric types are visible as span annotations in Phoenix after a successful batch evaluation run, with 100% write success rate under normal conditions.
- **SC-002**: Latency, token counts, and confidence score are present as filterable span attributes on 100% of finalize spans in production traces.
- **SC-003**: Faithfulness scores from online and batch evaluation for the same query are within +/-10% of each other.
- **SC-004**: The production Phoenix project contains zero spans from evaluation infrastructure when the agent runs with online evaluation enabled.
- **SC-005**: The CI golden suite detects latency regressions exceeding the configured p95 threshold and exits non-zero with a gate-specific message.
- **SC-006**: A change to the system prompt content produces a different `retrieval_agent.config.prompt_hash` value in the next trace.
- **SC-007**: Model comparison runs record the correct override model in Phoenix span attributes; settings hash differs between the two model runs.
- **SC-008**: Zero dead exports from the old graph architecture remain in the observability package public interface.
- **SC-009**: All components derive the Phoenix base URL through a single shared utility with no independent implementations remaining.
- **SC-010**: A natural-language question containing "health" in a domain context is included in evaluation rather than filtered as a system probe.
- **SC-011**: After a batch evaluation or golden suite run, zero spans from those scripts appear in the production Phoenix project; all their spans appear in the project named by `EvalSettings.eval_project_name` (default: `retrieval-agent-eval`). Agent traces triggered by CI acceptance calls go to the production project (GKE agent config is outside this repo's scope).
- **SC-012**: Online and batch evaluation use an identical evaluator list derived from `evaluation.yaml`; changing `metrics.phoenix` or `metrics.ragas` in the YAML propagates to both paths without any additional env var change.
- **SC-013**: `retrieval_agent.execution.tool_error_count` is present on 100% of finalize spans; traces with at least one tool failure show a value `> 0`, enabling Phoenix filter "tool_error_count > 0".
- **SC-014**: `retrieval_agent.execution.llm_timeout_occurred` is present on 100% of finalize spans; traces where the agent LLM timed out show `True`.

---

## Clarifications

### Session 2026-04-08

- Q: Should `log_evaluation` rename its parameter from `trace_id` to `span_id` (breaking, callers supply span ID) or keep the name and add documentation? → A: Option A — rename to `span_id`; callers must provide span IDs directly (breaking change accepted for correctness).
- Q: Should online eval factory recreation per request (assessment issue #18) be in scope? → A: Option A — add as P3 FR; factory instances cached at module level (FR-021).
- Q: Should latency and token span attributes supplement or replace the existing `adispatch_custom_event` calls in `ExecutionMeta`? → A: Option B — replace; custom event emission for these values removed to avoid dual-storage drift.
- Q: Should `AcceptanceGatesConfig` enforcement be unconditional or opt-in via a CLI flag? → A: Option A — always enforced unconditionally on every run (FR-015).
- Q: If `workflow_state.py` is found to have live references, should it be kept and documented or refactored away? → A: Option A — keep and document; add to CLAUDE.md file map and `evaluation/__init__.py` exports (FR-018).
- Q: When the Phoenix endpoint is unreachable during online evaluation, should the error be swallowed, propagated to the response `errors` list, or fail hard? → A: Option A — swallow silently; exception caught, logged at WARNING level, agent response unaffected (FR-022).
- Q: Where should the shared context text-extraction logic for FR-012 live? → A: `evaluation/context_utils.py` — standalone utility imported by both `TraceFetcher` and `online.py`.
- Q: What matching strategy should the health check filter use (FR-014)? → A: Option A — case-insensitive exact match against a fixed probe set; substring matching prohibited.
- Q: Should per-step model identity + params (temperature, max_tokens) be in scope for this branch? → A: Moot — already implemented. Agent node already emits `retrieval_agent.model.generation`, `model.temperature`, `model.max_tokens`, `feature.reflection_enabled`, `feature.max_tool_rounds`. Tool sequence already emitted by finalize node. Only `model_driven_planner_enabled` is missing (FR-010).
- Q: Should batch eval and golden suite routing to `retrieval-agent-eval` be an explicit requirement? → A: Option A — add FR-023; both scripts must call `register_tracing()` targeting `retrieval-agent-eval` before emitting spans.
- Q: Should RAGAS remain always-on or become opt-in (CLI flag / env var)? → A: Option A — always-on; documented as a calibration/benchmark layer, no opt-in flag needed.
- Q: Should online eval evaluator lists consolidate to `EvalSettings` (evaluation.yaml) as single source, or keep separate `ONLINE_EVAL__*` env vars? → A: Option A — consolidate; `online.py` reads from `EvalSettings.metrics`; `ONLINE_EVAL__PHOENIX_EVALUATORS` and `ONLINE_EVAL__RAGAS_METRICS` removed from `OnlineEvalConfig` (FR-024, SC-012).
- Q: What return type should `context_utils.py` use? → A: `list[str]` — one string per retrieved document; callers pass directly to RAGAS `faithfulness` and Phoenix evaluators without transformation; empty retrieval is `[]`.
- Q: If `model_override` references a model unavailable to the current provider, what should FR-009 do? → A: Record the override value as-is with no finalize-level validation; the LLM failure surfaces upstream through normal error paths.
- Q: How does the URL utility handle a URL with no path component (e.g., `http://phoenix:6006`)? → A: Return URL unchanged — it is already a valid base URL with no OTLP suffix to strip. Added as SC-3 in US-8 acceptance scenarios.
- Q: Should `TraceFetcher._get_client()` lock have a timeout for concurrent access before initialization? → A: No timeout — Phoenix client constructor is local object instantiation (no I/O), so lock contention is microseconds; outer request timeout is sufficient.
- Q: Should tool error count and LLM timeout flag be added to this branch or deferred? → A: Add to this branch as FR-025 and FR-026 — trivial implementation (data already available in existing state), zero risk, closes remaining gap in "did this trace have problems?" queries in Phoenix. Cost-per-trace remains deferred due to Vertex AI pricing complexity.
- Q: Where should the golden suite and batch eval Phoenix project name be configured — Makefile env var or evaluation.yaml? → A: `evaluation.yaml` — `EvalSettings.eval_project_name` field (default: `retrieval-agent-eval`). Scripts call `register_tracing()` with this value; CI agent process sets `OBSERVABILITY__PROJECT_NAME` to match. FR-023 and SC-011 updated accordingly.
- Q: Where should golden suite CI agent traces go (agent HTTP calls triggered by the script)? → A: Production `retrieval-agent` — CI (`deploy.yml`) calls an already-deployed GKE agent whose env vars are in Kubernetes manifests outside this repo. Changing the GKE agent's Phoenix project is out of scope. Only the script's own spans are routed to `eval_project_name`.

---

## Assumptions

- The Phoenix client SDK exposes `client.spans.add_span_annotation()` and `client.spans.get_span_annotations()` as the correct annotation API; verified against project memory before implementation.
- `model_override` is accessible from the LangGraph config dict in the finalize node via `config["configurable"]["model_override"]`.
- Rendered system prompt content is available as a string at the point where `compute_hash` is called in the finalize node.
- `AcceptanceGatesConfig` fields are correctly defined in `evaluation/config.py`; only the golden suite enforcement is missing.
- `workflow_state.py` has no live references from other modules; a codebase-wide search will confirm this before deletion. *(Superseded by plan.md Decision 10: live references found in `scripts/eval_full.py`, `tests/unit/test_workflow_state.py`, and `evaluation/__init__.py` — file is kept and documented per FR-018.)*
- The GRAPH golden dataset mode bug (sending NL to a Cypher endpoint) is deferred unless the dataset file is committed as part of this work.
- Per-step model identity and model params (temperature, max_tokens) are **already emitted** by the agent node as `retrieval_agent.model.generation`, `retrieval_agent.model.temperature`, and `retrieval_agent.model.max_tokens`. No new work needed; the planner uses the same effective model. SQL tool has no LLM — it is a pure HTTP call to AKB.
- Tool usage sequence is **already emitted** by the finalize node as `retrieval_agent.execution.tool_sequence`. No new work needed.
- Feature flags `reflection_enabled` and `max_tool_rounds` are **already emitted** by the agent node. `model_driven_planner_enabled` is the only flag currently absent (FR-010).
- Cost per trace and versioned/domain-specific golden datasets are deferred as additive scope beyond hardening. Tool error count (FR-025) and LLM timeout flag (FR-026) are in scope.
- RAGAS (faithfulness, answer_relevancy) runs unconditionally alongside Phoenix evaluators in every batch eval run; it serves as a calibration/benchmark layer. No opt-in flag is required or planned for this branch.
- There are 4 evaluation config locations: (1) `configs/settings.yaml` + `ONLINE_EVAL__*` env vars → `OnlineEvalConfig` for online eval behavior; (2) `configs/evaluation.yaml` → `EvalSettings` for batch eval, acceptance gates, and metrics; (3) `evaluation/data_model.py` → `EvaluationConfig` for per-run runtime overrides; (4) `.env` for local dev values. After FR-024, `evaluation.yaml` becomes the single source for evaluator lists used by both online and batch paths.
- The semantic mismatch between the hallucination evaluator and true hallucination detection (assessment issue 6) is noted but out of scope; it requires a separate feature with ground-truth-based detection.
