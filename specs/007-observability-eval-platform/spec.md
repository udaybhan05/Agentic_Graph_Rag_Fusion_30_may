# Feature Specification: Observability & Evaluation Platform

**Feature Branch**: `007-observability-eval-platform`
**Created**: 2026-04-03
**Status**: Draft
**Input**: User description: "Build observability & evaluation platform - see specs/007-observability-eval-platform/feature-input.md for detailed requirements"

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Automatic Quality Scoring After Each Query (Priority: P1)

As an operations engineer, I want every agent query to automatically receive quality scores (hallucination, answer relevancy) without manual intervention, so that I can monitor answer quality in real time via the trace viewer.

**Why this priority**: This is the core value proposition — moving from manual, ad-hoc evaluation to continuous, automated quality monitoring. Without this, the team has no visibility into production answer quality.

**Independent Test**: Can be fully tested by sending a query to the sync endpoint and verifying that quality annotations appear on the corresponding trace within 15 seconds, without any impact on the user's response time.

**Acceptance Scenarios**:

1. **Given** online evaluation is enabled, **When** a user sends a query to the sync endpoint, **Then** quality annotations (hallucination score, answer relevancy score) appear on the agent span within 15 seconds, and the user response is returned immediately without delay.
2. **Given** online evaluation is disabled (default), **When** a user sends a query, **Then** no evaluation runs and no annotations are created.
3. **Given** online evaluation is enabled with a 50% sample rate, **When** 100 queries are sent, **Then** approximately 50 queries receive annotations and the other 50 do not.
4. **Given** the evaluation model is unreachable or returns an error, **When** a user sends a query, **Then** the user receives a normal response and the evaluation failure is logged without affecting the user experience.
5. **Given** online evaluation is enabled, **When** the evaluation process makes its own LLM calls (e.g., to judge hallucination), **Then** those calls do not appear as traces in the agent's trace project.

---

### User Story 2 - Clean Trace Separation Between Agent and Evaluation (Priority: P1)

As a platform engineer, I want agent traces and evaluation traces to live in separate trace projects, so that I can analyze agent performance without noise from evaluation LLM calls.

**Why this priority**: Trace separation is foundational for all observability work — without it, evaluation LLM calls pollute agent traces, making performance analysis unreliable. This also unblocks clean KPI tracking and comparison workflows.

**Independent Test**: Can be fully tested by running the batch evaluation script and verifying that its LLM calls appear in a dedicated evaluation project while agent traces remain in the agent project.

**Acceptance Scenarios**:

1. **Given** the default configuration, **When** the batch evaluation script runs, **Then** all evaluation LLM traces appear in a dedicated evaluation trace project (not the agent trace project).
2. **Given** the agent is running, **When** queries are processed, **Then** agent traces remain in the agent trace project (unchanged from current behavior).
3. **Given** an operator sets a custom project name via environment variable, **When** the batch evaluation script runs, **Then** evaluation traces use the custom project name instead of the default.
4. **Given** the same configuration files, **When** the system runs locally or on a cloud cluster, **Then** trace routing behaves identically (no environment-specific code).

---

### User Story 3 - Rich Trace Metadata for Debugging and Comparison (Priority: P2)

As a developer debugging a poor-quality response, I want each trace to include the model version, feature flags, prompt version, and tool execution sequence, so that I can filter and compare traces by these attributes in the trace viewer.

**Why this priority**: Metadata enrichment enables effective debugging and model comparison workflows. It is high value but depends on having clean traces (P1 stories) to be useful.

**Independent Test**: Can be fully tested by sending a query and inspecting the resulting trace to verify that model name, feature flags, config hash, and tool sequence are visible as filterable attributes.

**Acceptance Scenarios**:

1. **Given** a trace is generated from a query, **When** I view the trace, **Then** the generation model name (e.g., the full model identifier including provider) is visible as a filterable attribute.
2. **Given** a trace is generated, **When** I view it, **Then** feature flag values (e.g., reflection enabled, max tool rounds) are visible as filterable attributes.
3. **Given** a query that uses multiple tools, **When** I view the trace, **Then** the tool execution sequence (e.g., the ordered list of tool names called) is visible as a single queryable attribute.
4. **Given** a deployment changes the system prompt, **When** I compare traces before and after, **Then** the config/prompt hash attribute differs between the two sets of traces.

---

### User Story 4 - Deployment Quality Gates (Priority: P2)

As a release manager, I want deployment pipelines to automatically verify answer quality before promoting to production, so that regressions are caught before they reach users.

**Why this priority**: Quality gates prevent regressions from shipping. This story depends on golden datasets and acceptance scripts working reliably, making it a natural P2 after the observability foundation is in place.

**Independent Test**: Can be fully tested by running the acceptance gate command locally and verifying it reports pass/fail based on golden suite results, latency thresholds, and confidence coverage.

**Acceptance Scenarios**:

1. **Given** all golden queries pass and metrics are within thresholds, **When** the acceptance gate runs, **Then** it exits with success (zero exit code) and reports all gates passed.
2. **Given** one golden query fails, **When** the acceptance gate runs, **Then** it exits with failure (non-zero exit code) and clearly identifies which gate failed and why.
3. **Given** the LLM endpoint is unreachable, **When** the acceptance gate runs, **Then** it fails immediately with a clear health-check error before running any queries.
4. **Given** custom thresholds are set in the evaluation configuration, **When** the acceptance gate runs, **Then** it uses those thresholds instead of defaults.

---

### User Story 5 - Versioned Golden Datasets (Priority: P3)

As a QA engineer, I want golden datasets to be versioned, domain-specific, and stored in a central location, so that I can maintain and evolve test suites without modifying code.

**Why this priority**: Golden datasets improve test reliability and maintainability, but the existing hardcoded suite already provides basic coverage. This story enhances what exists rather than enabling a new capability.

**Independent Test**: Can be fully tested by creating a golden dataset file, uploading it to cloud storage, downloading it, and running the golden query suite against the file-based dataset.

**Acceptance Scenarios**:

1. **Given** a golden dataset file in the standard format, **When** the golden query suite runs, **Then** it loads test cases from the file instead of hardcoded queries.
2. **Given** a golden dataset file, **When** it is uploaded to cloud storage, **Then** it can be downloaded and used by any environment (local or cloud).
3. **Given** a golden dataset file, **When** it is uploaded to the trace platform, **Then** it appears as a named dataset available for interactive experiments.
4. **Given** multiple dataset versions exist, **When** a specific version is requested, **Then** the correct version is loaded based on the version identifier.

---

### User Story 6 - KPI Visibility in Trace Platform (Priority: P3)

As an operations engineer, I want to query aggregate KPIs (p95 latency, tool error rate, token usage, confidence distribution) directly in the trace platform, so that I can monitor system health without building custom dashboards.

**Why this priority**: Most KPI data is already captured by auto-instrumentation. This story fills gaps (tool sequence, structured error reasons) to make the data fully queryable. Value is incremental over existing capabilities.

**Independent Test**: Can be fully tested by sending several queries (including some that trigger tool errors) and verifying that latency, token usage, tool sequence, and error reasons are filterable in the trace platform.

**Acceptance Scenarios**:

1. **Given** several queries have been processed, **When** I filter traces by latency range, **Then** I see only traces within that range.
2. **Given** a query that causes a tool failure, **When** I view the trace, **Then** the tool failure span includes a structured error reason attribute.
3. **Given** a query that uses multiple tools, **When** I view the root span, **Then** the tool execution sequence is visible as a single queryable attribute.
4. **Given** LLM calls are made during queries, **When** I examine traces, **Then** token usage (prompt tokens, completion tokens) and cost are visible per LLM call.

---

### Edge Cases

- What happens when the evaluation model is down or rate-limited during online evaluation? — Evaluation silently fails; user response is unaffected; failure is logged.
- What happens when a query produces no retrieved contexts? — Evaluators that require contexts (e.g., hallucination) are skipped; evaluators that don't (e.g., answer relevancy) still run.
- What happens when the sample rate is set to a value outside 0.0-1.0? — The system rejects invalid values at configuration load time (Pydantic validation error).
- What happens when the trace platform is unreachable during online evaluation? — Annotation logging fails silently; the evaluation results are logged locally but not persisted to the platform.
- What happens when a golden dataset file is malformed (invalid entries)? — The golden suite reports a clear parsing error identifying the problematic line and skips the invalid entry.
- What happens when a deployment quality gate times out? — The gate fails with a timeout error and non-zero exit code, preventing deployment.

## Requirements *(mandatory)*

### Functional Requirements

#### Online Evaluation

- **FR-001**: System MUST automatically run quality evaluations in the background after each synchronous query when online evaluation is enabled.
- **FR-002**: System MUST return the user response immediately, without waiting for online evaluation to complete.
- **FR-003**: System MUST support configurable sampling — only a configurable fraction of queries (0.0 to 1.0) trigger evaluation.
- **FR-004**: System MUST ensure that evaluation failures never affect the user's query response (status code, content, or latency).
- **FR-005**: System MUST suppress evaluation LLM call traces so they do not appear in the agent's trace project.
- **FR-006**: System MUST log a structured event on evaluation completion including evaluator names, scores, and evaluation latency.
- **FR-007**: System MUST support configuring which evaluators and metrics run during online evaluation via configuration files and environment variables.
- **FR-008**: Online evaluation scope MUST be limited to the synchronous query endpoint. Streaming/copilot endpoint evaluation is out of scope.

#### Trace Separation

- **FR-009**: Evaluation scripts MUST route their traces to a dedicated evaluation trace project, separate from the agent trace project.
- **FR-010**: Agent traces MUST remain in the agent trace project (no change to current behavior).
- **FR-011**: The evaluation trace project name MUST be overridable via environment variable.
- **FR-012**: Trace routing MUST work identically in local and cloud environments with no environment-specific code.

#### Per-Trace Metadata

- **FR-013**: Each agent trace MUST include the generation model name as a filterable attribute.
- **FR-014**: Each agent trace MUST include feature flag values (e.g., reflection enabled, max tool rounds) as filterable attributes.
- **FR-015**: Each agent trace MUST include a config/prompt version hash that changes when the system prompt or key settings change.
- **FR-016**: Each agent trace MUST include the tool execution sequence as a single queryable attribute on the root span (not requiring traversal of child spans). Also satisfies KPI Tracking requirements.
- **FR-017**: Each agent trace MUST include model parameters (temperature, max tokens) as attributes.

#### Deployment Quality Gates

- **FR-018**: System MUST provide a single command to run all quality gates locally and report pass/fail.
- **FR-019**: Quality gates MUST include: golden suite pass ratio, p95 latency threshold, and confidence coverage threshold.
- **FR-020**: Quality gates MUST perform a health-check preflight — fail immediately if the LLM endpoint is unreachable.
- **FR-021**: Gate thresholds MUST be configurable via configuration files.
- **FR-022**: Failed gates MUST produce a non-zero exit code and a clear failure message identifying which gate failed.
- **FR-023**: Quality gates MUST be integrable into CI/CD pipelines as a post-deployment verification step.

#### Golden Datasets

- **FR-024**: Golden datasets MUST be stored as versioned files in a standard line-delimited format (one test case per line).
- **FR-025**: Each golden dataset entry MUST include at minimum: the query text, expected tool path, and version identifier.
- **FR-026**: Golden datasets MUST be uploadable to and downloadable from cloud storage.
- **FR-027**: Golden datasets MUST be uploadable to the trace platform for interactive experiments.
- **FR-028**: The golden query suite MUST support loading test cases from dataset files in addition to hardcoded queries.
- **FR-029**: At least one initial golden dataset MUST be created from the existing hardcoded queries.

#### KPI Tracking

- **FR-031**: Tool failure spans MUST include structured error reason attributes.
- **FR-032**: All KPI data (latency, token usage, cost, tool sequence, tool error rate, confidence) MUST be queryable via trace platform UI filters.

#### Quality Evaluators

- **FR-033**: Online evaluation MUST default to a lightweight evaluator set (hallucination scoring and answer relevancy).
- **FR-034**: Batch evaluation MUST support the full evaluator set (hallucination, QA, relevance, faithfulness, answer relevancy).
- **FR-035**: Evaluators that require retrieved contexts MUST be automatically skipped when contexts are unavailable.
- **FR-036**: Adding or removing evaluators MUST be achievable through configuration changes only (no code changes required).

### Key Entities

- **Trace**: A recorded execution path of a single query through the agent, including all LLM calls, tool invocations, and timing data. Enriched with metadata attributes for filtering.
- **Annotation**: A quality score attached to a trace span, produced by an evaluator (e.g., hallucination score of 0.95). Stored in the trace platform.
- **Golden Dataset**: A versioned collection of test queries with expected behaviors, used for regression testing and quality gates.
- **Quality Gate**: A pass/fail check run before deployment, comparing system behavior against defined thresholds (pass ratio, latency, confidence).
- **Evaluator**: A component that assesses a single quality dimension of an agent response (e.g., hallucination, relevance, faithfulness).
- **Trace Platform**: The observability backend used to store and query traces and annotations. Currently **Phoenix OSS** (Arize Phoenix).

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Quality annotations appear on agent traces within 15 seconds of query completion when online evaluation is enabled, with zero impact on user-perceived response time.
- **SC-002**: 100% of evaluation script traces are routed to the dedicated evaluation project — zero evaluation LLM calls appear in the agent trace project.
- **SC-003**: A single command runs all quality gates and reports pass/fail in under 5 minutes for a 15-query golden suite.
- **SC-004**: Operators can filter traces by model version, feature flags, and tool sequence without any custom tooling.
- **SC-005**: All KPI data (latency, tokens, cost, tool sequence, error reasons) is queryable with standard filters in the trace platform.
- **SC-006**: Golden datasets are versioned and loadable from cloud storage — the golden suite does not depend on hardcoded queries.
- **SC-007**: The platform behaves identically in local and cloud environments — configuration differences are limited to environment variables only.
- **SC-008**: Online evaluation can be enabled or disabled, and its evaluator set can be changed, through configuration alone — no code deployment required.

## Clarifications

### Session 2026-04-03

- Q: What does the full configuration picture look like? → A: New `online_eval:` section in `configs/settings.yaml` with 6 fields (enabled, sample_rate, phoenix_evaluators, ragas_metrics, concurrency, model); environment variable overrides via `ONLINE_EVAL__*` prefix; eval script trace separation via `OBSERVABILITY__PROJECT_NAME` env var; existing `evaluation.yaml` (pipeline, metrics, acceptance_gates) unchanged; no new config files.
- Q: What work is needed in other repos/infra to make this work? → A: GKE ConfigMaps must add `ONLINE_EVAL__ENABLED`, `ONLINE_EVAL__SAMPLE_RATE`, and `OBSERVABILITY__PROJECT_NAME` for eval scripts. CI/CD pipeline (`.ci/deploy.yml` or equivalent) must add a post-deploy verification step calling `make acceptance`. No changes needed to Phoenix (auto-indexes new attributes) or GCS (bucket already configured). No new infrastructure services required.

## Configuration Shape

### Online Evaluation (new section in `configs/settings.yaml`)

```yaml
online_eval:
  enabled: false              # Opt-in, disabled by default
  sample_rate: 1.0            # 0.0 = never, 1.0 = always
  phoenix_evaluators:
    - hallucination
  ragas_metrics:
    - answer_relevancy
  concurrency: 3              # Max concurrent eval LLM calls per query
  model: ""                   # Empty = inherit from evaluation.yaml pipeline.model
```

### Environment Variable Overrides

| Variable | Type | Example | Maps To |
|----------|------|---------|---------|
| `ONLINE_EVAL__ENABLED` | bool | `true` | `online_eval.enabled` |
| `ONLINE_EVAL__SAMPLE_RATE` | float | `0.5` | `online_eval.sample_rate` |
| `ONLINE_EVAL__PHOENIX_EVALUATORS` | list | `["hallucination","qa"]` | `online_eval.phoenix_evaluators` |
| `ONLINE_EVAL__RAGAS_METRICS` | list | `["answer_relevancy","faithfulness"]` | `online_eval.ragas_metrics` |
| `ONLINE_EVAL__CONCURRENCY` | int | `5` | `online_eval.concurrency` |
| `ONLINE_EVAL__MODEL` | str | `vertex_ai/gemini-2.5-flash` | `online_eval.model` |
| `OBSERVABILITY__PROJECT_NAME` | str | `retrieval-agent-eval` | Eval script trace project name |

### Existing Configuration (unchanged)

- `configs/evaluation.yaml` — batch pipeline settings, metric lists, acceptance gate thresholds remain as-is
- `configs/settings.yaml` — `observability:` section (agent trace project name) remains as-is
- Configuration hierarchy: env vars > YAML files > Pydantic defaults

## External Dependencies & Infrastructure Work

### Required Changes Outside This Repository

1. **GKE ConfigMaps** (infra repo): Add environment variables to the agent deployment ConfigMap:
   - `ONLINE_EVAL__ENABLED=true` — to enable online evaluation in production
   - `ONLINE_EVAL__SAMPLE_RATE=0.5` — to control evaluation sampling rate
   - `OBSERVABILITY__PROJECT_NAME=retrieval-agent-eval` — for eval script trace separation (if eval scripts run as separate pods/jobs)

2. **CI/CD Pipeline** (infra repo or `.ci/deploy.yml`): Add a post-deployment verification step:
   - Run `make acceptance` (or `uv run python scripts/run_agentic_acceptance.py`) after deployment
   - Gate on exit code: 0 = pass, non-zero = fail
   - Requires the deployed agent endpoint to be reachable from the CI runner

### No Changes Required

- **Phoenix**: Auto-indexes all new span attributes — no schema changes, no project pre-creation needed
- **GCS**: Bucket access is already configured for the evaluation pipeline — golden dataset upload/download uses existing credentials
- **No new infrastructure services**: No message queues, no new databases, no new containers — all evaluation runs in-process via `asyncio.create_task()`

## Assumptions

- The trace platform (Phoenix OSS) is already deployed and accessible in both local and cloud environments.
- The existing evaluation infrastructure (evaluator factories, metric factories, result loggers, data models) is stable and tested from prior work.
- The trace suppression utility already exists and works correctly for preventing trace emission.
- The golden query suite and acceptance scripts are functional and tested.
- Cloud storage bucket access is already configured for the evaluation pipeline.
- CI/CD pipeline access is available for integrating quality gates. External work required: add a post-deploy step to the CI/CD pipeline calling `make acceptance` (see "External Dependencies & Infrastructure Work" section).
- Streaming/copilot endpoint online evaluation is explicitly deferred to a follow-up effort.

## Out of Scope

- Automated alerting (e.g., Slack, PagerDuty) when KPIs degrade.
- User feedback collection (thumbs up/down) as annotations.
- Cost management and per-department cost attribution.
- Online evaluation on the streaming/copilot endpoint.
- Smart sampling strategies (e.g., always evaluate low-confidence responses).
- Custom dashboards beyond what the trace platform provides natively.
- A second trace provider for online evaluation — trace suppression is used instead.
