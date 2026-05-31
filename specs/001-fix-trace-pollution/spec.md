# Feature Specification: Fix Trace Pollution in Phoenix `retrieval-agent` Project

**Feature Branch**: `001-fix-trace-pollution`  
**Created**: 2026-04-20  
**Status**: Draft  
**Input**: User description: "The Phoenix instance on dev (port 16007, forwarded from svc/phoenix in ignition-internal) has ~1.6M spans in the retrieval-agent project. A large majority are noise — only a fraction are legitimate agent spans. The noise includes bare HTTPX client spans, CORS preflights, evaluation span leaks, and glass-box polling spans."

## Problem Analysis

The `retrieval-agent` Phoenix project on dev has accumulated **~1.6M spans**, of which an estimated **74% are noise**. Only ~26% are legitimate agent traces (e.g. `acompletion`, `agent`, `finalize`, `tools`, `weaviate-hybrid-search`).

### Noise categories (from 500-span sample)

| Category | Approximate share | Root cause |
| -------- | ----------------- | ---------- |
| Bare HTTPX client spans | ~44% | HTTPX instrumentor names spans as bare HTTP methods (`GET`, `POST`). The existing span filter expects `"get http..."` prefix patterns that never match bare method names. |
| CORS preflight spans | ~19% | `OPTIONS` requests are not excluded by the FastAPI `excluded_urls` config, nor caught by the span filter function. |
| Evaluation span leaks | ~9% | `create_span()` uses raw OTEL `tracer.start_as_current_span()` which ignores the `_SUPPRESS_INSTRUMENTATION_KEY` set by `suppress_tracing()`. All `create_span()` callers are evaluation code — these spans leak into the production project. |
| Glass-box polling spans | ~2% | `GET /api/glass-box/tools` and `GET /api/glass-box/threads/*/state` from GBBE polling are not excluded from tracing. |
| Legitimate spans | ~26% | Agent workflow spans that should be preserved. |

### Impact

- Phoenix query performance degrades (timeouts on queries over noisy data)
- Trace exploration is cluttered — finding real agent traces requires manual filtering
- Span growth rate is unsustainable (~1.6M and growing)
- Observability costs (storage, query, export) are inflated ~4x

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Clean Agent Traces (Priority: P1)

As a developer investigating agent behavior on the dev Phoenix instance, I want the `retrieval-agent` project to contain only legitimate agent traces so that I can quickly find and analyze real interactions without wading through noise.

**Why this priority**: This is the core problem. Without clean traces, Phoenix is effectively unusable for debugging agent behavior — the signal-to-noise ratio makes investigation impractical.

**Independent Test**: After deployment, sample 500 spans from the `retrieval-agent` project. Verify that bare HTTP method spans (`GET`, `POST`, `PUT`, `PATCH`, `DELETE`, `HEAD`) no longer appear, and that CORS `OPTIONS` spans are absent.

**Acceptance Scenarios**:

1. **Given** the agent is running on dev with HTTPX and FastAPI instrumentation enabled, **When** the agent processes queries that trigger outbound HTTP calls to the knowledge base, **Then** no bare-method HTTPX client spans (named just `GET`, `POST`, etc.) appear in the `retrieval-agent` Phoenix project.
2. **Given** the agent receives CORS preflight requests, **When** browsers send `OPTIONS` requests, **Then** no `OPTIONS` spans appear in the Phoenix project.
3. **Given** the existing span filter function runs, **When** a span named `POST /copilot` or `GET /api/internal/query` is processed, **Then** it passes through the filter and is exported normally.

---

### User Story 2 - Evaluation Spans Isolated (Priority: P1)

As a developer running online evaluations, I want evaluation spans to be suppressed from the `retrieval-agent` project so that eval workloads don't contaminate production traces.

**Why this priority**: Evaluation spans (RAGAS metrics, Phoenix evaluators, result logging) account for ~9% of noise. More critically, they create false traces that look like real agent activity, confusing debugging and analytics.

**Independent Test**: Trigger an online evaluation run while `suppress_tracing()` is active. Verify that no spans from `create_span()` callers (evaluators, metrics, result logger) appear in the `retrieval-agent` project.

**Acceptance Scenarios**:

1. **Given** online evaluation is enabled and `suppress_tracing()` wraps the evaluation code, **When** evaluators and metrics execute and call `create_span()`, **Then** no evaluation spans (`ragas_metric`, `phoenix_evaluator`, `log_results_batch`) appear in the `retrieval-agent` project.
2. **Given** OTEL's `_SUPPRESS_INSTRUMENTATION_KEY` is not set (normal agent execution), **When** `create_span()` is called, **Then** spans are created normally (no regression).
3. **Given** the OpenInference library is not installed, **When** `create_span()` is called within a suppress context, **Then** it falls back gracefully to a no-op span without errors.

---

### User Story 3 - Polling Endpoints Excluded (Priority: P2)

As a developer, I want glass-box polling endpoints to be excluded from tracing so that high-frequency health/status checks don't generate spans.

**Why this priority**: Polling spans are only ~2% of current noise, but they are high-frequency and will accumulate. Excluding them at the instrumentation level is efficient and prevents span object creation entirely.

**Independent Test**: Simulate GBBE polling by sending `GET /api/glass-box/tools` and `GET /api/glass-box/threads/{uuid}/state` requests. Verify no spans are created for these endpoints.

**Acceptance Scenarios**:

1. **Given** the FastAPI instrumentor has updated `excluded_urls`, **When** a `GET /api/glass-box/tools` request arrives, **Then** no span is created.
2. **Given** the `excluded_urls` pattern includes `/api/glass-box/threads`, **When** a `GET /api/glass-box/threads/{uuid}/state` request arrives, **Then** no span is created (substring match).
3. **Given** the HTTPX client exclusion list includes glass-box URLs, **When** the agent makes outbound calls to glass-box endpoints, **Then** no HTTPX client spans are created for those calls.
4. **Given** the updated exclusions, **When** `POST /copilot` or `POST /api/internal/query` requests arrive, **Then** spans ARE created normally (no false exclusion).

---

### Edge Cases

- What happens if the OpenInference library is not installed (e.g. local dev without Phoenix)? The suppression check in `create_span()` must fall back gracefully.
- What happens if a new legitimate span is named with a bare HTTP method word (e.g. a tool named `"get"`)? This is currently not the case — all tool/agent/LLM spans use descriptive names — but the filter should be documented as filtering bare single-word HTTP methods.
- What happens with `PROPFIND` (WebDAV probe) requests? They should be filtered as noise alongside `OPTIONS`.
- What happens to existing noisy spans already in Phoenix? They age out naturally via Phoenix retention policy — no manual cleanup needed.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: The span filter MUST reject spans whose name is a bare HTTP method (`GET`, `POST`, `PUT`, `PATCH`, `DELETE`, `HEAD`) — these are HTTPX client instrumentor spans that carry no useful routing information.
- **FR-002**: The span filter MUST reject spans whose name starts with `OPTIONS` or `PROPFIND` (regardless of whether a route path follows) — these are CORS preflights and WebDAV probes.
- **FR-003**: The span filter MUST NOT reject spans that include a route path after the HTTP method (e.g. `POST /copilot`, `GET /api/internal/query`) — these are legitimate FastAPI server spans.
- **FR-004**: The manual span creation utility (`create_span()`) MUST respect the tracing suppression mechanism. When the suppression key is active, it MUST yield a no-op span instead of creating a real one.
- **FR-005**: The suppression check in `create_span()` MUST fall back gracefully (yield no-op span) if the suppression key import is unavailable.
- **FR-006**: The FastAPI instrumentor MUST exclude glass-box polling endpoints (`/api/glass-box/tools`, `/api/glass-box/threads`) from span creation.
- **FR-007**: The HTTPX client instrumentor MUST exclude glass-box polling URLs from span creation as a defense-in-depth measure.
- **FR-008**: All existing span filtering behavior (exact matches, suffix matches, existing HTTP prefix matches) MUST continue to work unchanged.
- **FR-009**: The system MUST have unit tests covering the updated span filter logic and the `create_span()` suppression behavior.

### Key Entities

- **Span**: An OpenTelemetry trace span with a name, kind, attributes, and parent context. The span name determines whether it passes through the filter.
- **Span Filter**: A component in the export pipeline that inspects span names and drops noise before spans reach the Phoenix collector.
- **Suppression Context**: An OTEL context variable (`_SUPPRESS_INSTRUMENTATION_KEY`) that, when active, signals instrumentors to skip span creation.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: After deployment, a 500-span sample from the `retrieval-agent` Phoenix project shows less than 10% noise spans (down from 74%).
- **SC-002**: No bare HTTP method spans (`GET`, `POST`, `PUT`, `PATCH`, `DELETE`, `HEAD`) appear in the project.
- **SC-003**: No `OPTIONS` or `PROPFIND` spans appear in the project.
- **SC-004**: No evaluation spans (`ragas_metric`, `phoenix_evaluator`, `log_results_batch`) appear in the `retrieval-agent` project when online eval is running.
- **SC-005**: All legitimate spans continue to appear: `acompletion`, `agent`, `finalize`, `tools`, `weaviate-hybrid-search`, `POST /copilot`, `POST /api/internal/query`.
- **SC-006**: Span growth rate drops proportionally (from ~1.6M+ accumulated to a rate consistent with actual agent usage).
- **SC-007**: Existing linting (`make lint`) and unit tests (`make test`) pass with zero regressions.

## Assumptions

- The HTTPX instrumentor's `_get_default_span_name()` returns bare HTTP method names (e.g. `"GET"`, `"POST"`) — this was confirmed by code analysis and matches observed behavior.
- FastAPI server span names always include the route path (e.g. `"POST /copilot"`) and are never bare HTTP methods — confirmed by the instrumentor's naming convention.
- All callers of `create_span()` are evaluation code — confirmed by grep; no agent/graph/tool code calls it.
- Phoenix retention policy will naturally age out existing noisy spans — no manual deletion is required.
- The `_SUPPRESS_INSTRUMENTATION_KEY` import pattern from `opentelemetry.context` is stable and used elsewhere in the codebase (evaluators/base.py, metrics/base.py).
