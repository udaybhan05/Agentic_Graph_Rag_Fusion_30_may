# Feature Input: Observability & Evaluation Platform

**For use with**: `/speckit.specify`
**Branch**: `007-observability-eval-platform`
**Created**: 2026-04-03

---

## Feature Description

Build a production-ready observability and evaluation platform for the retrieval agent. The system must support background (online) evaluation after each query, Phoenix project separation to avoid trace noise, CI/CD quality gates before deployment, configurable golden datasets, and comprehensive KPI tracking. Everything must work identically locally and on GKE — no environment-specific code, only env var overrides.

---

## Problem Statement

Phoenix OSS is deployed on GKE and collects traces from the agent, but:

1. **No evaluation runs in production** — `run_batch_evaluation.py` must be run manually; no automated evaluation happens after queries
2. **No trace separation** — agent traces, eval LLM calls, and other services all land in the same Phoenix project, creating noise
3. **No deployment quality gates** — `run_agentic_acceptance.py` exists but isn't wired into CI/CD; deployments can ship regressions
4. **No per-trace metadata** — traces lack model versions, feature flags, and config snapshots needed for debugging and comparison
5. **Golden datasets are ad-hoc** — no versioning, no domain-specific sets, no structured storage
6. **Eval scripts pollute agent traces** — eval pipeline's own LLM calls (Gemini judging hallucination) get traced to the `retrieval-agent` project

---

## Requirements

### REQ-1: Background Async Evaluation (Online Eval)

**Problem**: Phoenix OSS has no built-in online evaluation. Evaluation only happens when someone manually runs `run_batch_evaluation.py`. On GKE, nobody runs it, so traces have zero annotations.

**Solution**: After each query on the sync endpoint (`/api/internal/query`), the agent fires a background evaluation task (`asyncio.create_task`). The user gets their response immediately; evaluation runs in background (~5-15s) and logs annotations to the original agent span.

**Pattern**: `asyncio.create_task()` — already used in `copilot.py` (line 1075) for `_upsert_conversation_metadata`.

**Configuration** (`OnlineEvalConfig` in `config.py`):
- `enabled: bool = False` — opt-in, disabled by default; enable via `ONLINE_EVAL__ENABLED=true`
- `sample_rate: float = 1.0` — fraction of queries to evaluate (0.0-1.0); default evaluates all
- `phoenix_evaluators: list[str] = ["hallucination"]` — lightweight default
- `ragas_metrics: list[str] = ["answer_relevancy"]` — doesn't require retrieved contexts
- `concurrency: int = 3` — bounded concurrent eval LLM calls per query
- `model: str = ""` — empty = read from evaluation.yaml / LLM_MODEL

**Scope**: Sync query endpoint only (`/api/internal/query`). Copilot/streaming endpoint deferred to follow-up (requires state reconstruction from AG-UI events).

**Trace handling**: Use `suppress_tracing()` during eval LLM calls so they don't pollute the `retrieval-agent` project. Annotations are logged to the original agent span via `ResultLogger`.

**Key behaviors**:
- Eval failure never affects the user response (try/except at top level)
- Sampling uses random coin flip per query based on `sample_rate`
- Reuses existing infrastructure: `EvaluatorFactory`, `MetricFactory`, `ResultLogger`, `RAGSample`
- Extracts `RAGSample` from completed graph state (query, answer, ToolMessages for retrieved_contexts)
- Logs structured event on completion: `online_eval_complete` with evaluator count, scores, latency

**Affected files**:
- New: `src/retrieval_agent/evaluation/online.py`
- Modified: `src/retrieval_agent/core/config.py` (add `OnlineEvalConfig`)
- Modified: `src/retrieval_agent/api/routes/query.py` (~5 lines + 2 imports)
- Modified: `configs/settings.yaml` (add `online_eval:` section)

**Acceptance Criteria**:
1. With `ONLINE_EVAL__ENABLED=true`, annotations appear on agent spans in Phoenix after queries
2. With `ONLINE_EVAL__ENABLED=false` (default), no eval runs
3. With `ONLINE_EVAL__SAMPLE_RATE=0.0`, no eval runs even when enabled
4. Eval failure does not affect query response time or status
5. Eval LLM calls do not appear in `retrieval-agent` Phoenix project (suppressed)
6. `online_eval_complete` log event includes evaluator names, scores, and latency

---

### REQ-2: Phoenix Project Separation

**Problem**: Agent traces, eval pipeline LLM calls, and glass-box-backend traces all land in Phoenix. Eval pipeline's Gemini calls for hallucination scoring mix with real agent traces, making it hard to analyze agent performance.

**Solution**: Route eval traces to a separate `retrieval-agent-eval` project. The mechanism is the `openinference.project.name` OTEL resource attribute, set when `register_tracing()` initializes the TracerProvider.

**Changes**:
1. Eval scripts (`run_batch_evaluation.py`, `eval_full.py`, `run_model_comparison.py`) set `os.environ.setdefault("OBSERVABILITY__PROJECT_NAME", "retrieval-agent-eval")` before calling `register_tracing()`. This defaults to the eval project but respects any external override (ConfigMap, .env, manual).
2. Online eval (REQ-1) uses `suppress_tracing()` — no eval traces at all, only annotations on agent spans.
3. Agent process continues using `retrieval-agent` as its project name (no change).

**Target Phoenix projects**:
| Project | Source | Content |
|---------|--------|---------|
| `retrieval-agent` | Agent process | Agent traces + eval annotations (scores) on agent spans |
| `retrieval-agent-eval` | Eval scripts (batch, compare) | Eval pipeline's own LLM calls, timing, costs |
| `glass-box-backend` | Separate service | Glass box backend traces (unchanged) |

**Affected files**:
- Modified: `scripts/run_batch_evaluation.py` (1 line: `os.environ.setdefault`)
- Modified: `scripts/eval_full.py` (1 line)
- Modified: `scripts/run_model_comparison.py` (1 line)

**Acceptance Criteria**:
1. `make eval-full` traces appear in `retrieval-agent-eval` project (not `retrieval-agent`)
2. Agent traces remain in `retrieval-agent` project (unchanged)
3. Setting `OBSERVABILITY__PROJECT_NAME=custom` overrides the default for eval scripts
4. Works identically locally and on GKE (no environment-specific code)

---

### REQ-3: CI/CD Quality Gates

**Problem**: `run_agentic_acceptance.py` exists with 3 gates (golden pass ratio, p95 latency, confidence coverage) but isn't wired into the deployment pipeline. Deployments can ship regressions.

**Solution**: Formalize the acceptance gates as a required pre-deployment step. The script already works; it needs to be integrated into the CI/CD flow and the golden suite must pass with auth headers.

**Gates** (thresholds from `configs/evaluation.yaml` → `acceptance_gates:`):
| Gate | Threshold | What it checks |
|------|-----------|----------------|
| Golden suite pass ratio | min 100% (`1.0`) | All 15 golden queries (SQL + Graph + LRA) must pass |
| LRA p95 latency | max 15,000ms | p95 of LRA query response times |
| Confidence coverage | min 80% (`0.8`) | LRA responses include confidence metadata |

Plus LLM health preflight — fail immediately if LLM is unreachable.

**Changes**:
1. Wire `run_agentic_acceptance.py` into `.ci/deploy.yml` as a post-deploy verification step (or pre-deploy gate if test environment is available)
2. Ensure `golden_query_suite.py` works with auth (`KNOWLEDGE_BASE__PROXY_SECRET`) — already fixed in current branch
3. Add `make acceptance` target to Makefile for local testing

**Affected files**:
- Modified: `.ci/deploy.yml` (add acceptance gate step)
- Modified: `Makefile` (add `acceptance` target)
- No changes to `run_agentic_acceptance.py` (already functional)

**Acceptance Criteria**:
1. `make acceptance` runs all 3 gates locally and reports pass/fail
2. CI/CD pipeline runs acceptance gates after deployment
3. Failed gates produce non-zero exit code and clear failure message
4. Thresholds are configurable via `configs/evaluation.yaml`

---

### REQ-4: Per-Trace Metadata

**Problem**: Traces in Phoenix lack structured metadata needed for debugging, comparison, and filtering. You can't filter traces by which model was used, what feature flags were active, or which prompt version generated the response.

**Solution**: Enrich trace metadata with structured attributes. The agent already sets some metadata via `with_trace_context()` and span attributes. Extend this with:

**Required metadata per trace**:
| Category | Attributes | Where set |
|----------|-----------|-----------|
| Models | `model.generation` (e.g., `vertex_ai/gemini-2.5-flash`), `model.planner` (if different), `model.sql` (if different) | Agent node, tool nodes |
| Model params | `model.temperature`, `model.max_tokens` | Agent node |
| Feature flags | `feature.verifier_enabled`, `feature.reflection_enabled`, `feature.max_tool_rounds` | Graph compilation / agent node |
| Config version | `config.prompt_hash` (hash of system prompt), `config.settings_hash` (hash of key settings) | Graph invocation |
| Execution | `execution.tool_rounds`, `execution.tool_sequence` (e.g., `["legal_search","sql_search"]`), `execution.confidence` | Finalize node (existing) |

**Implementation**: Use existing `add_node_attributes()` and `set_span_attributes()` from `observability/attributes.py` to add these as OpenTelemetry span attributes. Phoenix indexes them and makes them filterable/searchable.

**Affected files**:
- Modified: `src/retrieval_agent/graph/nodes/agent.py` (add model/param attributes)
- Modified: `src/retrieval_agent/graph/nodes/finalize.py` (add execution metadata)
- Modified: `src/retrieval_agent/graph/retrieval_graph.py` (add config version attributes)
- Possibly: `src/retrieval_agent/observability/attributes.py` (add helper for new attribute types)

**Acceptance Criteria**:
1. Traces in Phoenix show generation model name as a filterable attribute
2. Traces show feature flag values (verifier on/off, reflection on/off)
3. Traces show tool execution sequence
4. Config/prompt hash changes between deployments are visible in traces
5. No performance impact (attributes are small strings/numbers)

---

### REQ-5: KPI Tracking

**Problem**: While individual traces capture latency and token counts, there's no structured way to track aggregate KPIs across queries. You can't easily answer "what's our p95 latency this week?" or "what's the tool error rate?"

**Solution**: Ensure all KPI-relevant data is captured as span attributes so Phoenix can aggregate them. The KPIs themselves are computed from trace data — no separate metrics store needed for v1.

**KPIs to track**:
| KPI | Source | How captured |
|-----|--------|-------------|
| Latency (p50, p95) | Span duration | Already captured by Phoenix auto-instrumentation |
| Timeout rate | Spans with status ERROR + timeout | Span status + error attributes |
| Token usage per trace | LiteLLM instrumentation | Already captured (prompt_tokens, completion_tokens) |
| Cost per trace | LiteLLM cost tracking | Already captured via LiteLLM instrumentor |
| Tool usage sequence | Tool node execution order | REQ-4 `execution.tool_sequence` attribute |
| Tool error rate | Failed tool calls / total tool calls | Tool node error tracking (existing) |
| Top tool failure reasons | Error messages from tool nodes | Error attributes on tool spans |
| Confidence distribution | Finalize node confidence output | Already captured as `confidence` attribute |

**What's missing** (needs implementation):
- Tool usage sequence as a single attribute (currently requires traversing child spans)
- Tool error rate aggregation (currently per-span, need to ensure consistent error attribution)
- Structured error reasons on tool failure spans

**Affected files**:
- Modified: `src/retrieval_agent/graph/nodes/tool_node.py` (structured error attributes)
- Modified: `src/retrieval_agent/graph/nodes/finalize.py` (tool sequence attribute)
- Potentially: `src/retrieval_agent/observability/attributes.py` (helpers)

**Acceptance Criteria**:
1. Phoenix can filter traces by latency range
2. Token usage is visible per trace and per LLM call
3. Tool execution sequence is a single queryable attribute on the root span
4. Tool failures have structured error reason attributes
5. All KPI data is queryable via Phoenix UI filters

---

### REQ-6: Quality Evaluators

**Problem**: The evaluation pipeline supports 5 evaluators (3 Phoenix + 2 RAGAS) but they must be explicitly run via scripts. Online eval (REQ-1) needs a lightweight default set.

**Solution**: Use existing evaluator infrastructure with two tiers:

**Tier 1 — Online eval (background, per-query)**:
- `hallucination` (Phoenix) — most critical, catches factual grounding issues
- `answer_relevancy` (RAGAS) — doesn't require retrieved contexts, fast

**Tier 2 — Batch eval (manual/scheduled, periodic)**:
- All Tier 1 evaluators, plus:
- `qa` (Phoenix) — answer correctness given context
- `relevance` (Phoenix) — context relevance to query
- `faithfulness` (RAGAS) — claim support in context

**Configuration**: Online eval tier is configured via `OnlineEvalConfig` (REQ-1). Batch eval tier uses existing `configs/evaluation.yaml` → `metrics:` section.

**No new evaluator code needed** — this requirement formalizes which evaluators are used where and ensures the existing infrastructure supports both online and batch modes.

**Acceptance Criteria**:
1. Online eval runs Tier 1 evaluators by default (configurable)
2. Batch eval runs all configured evaluators (existing behavior)
3. Evaluators that require `retrieved_contexts` are skipped when contexts are unavailable (existing behavior)
4. Adding/removing evaluators is config-only (no code changes)

---

### REQ-7: Golden Datasets

**Problem**: Golden datasets are ad-hoc. The golden query suite (`golden_query_suite.py`) has 15 hardcoded queries. There's no versioning, no domain-specific sets, and no structured storage.

**Solution**: Versioned golden datasets stored in GCS, with upload to Phoenix Datasets & Experiments for interactive use.

**Storage**:
- **Source of truth**: GCS bucket (already configured in `configs/evaluation.yaml` → `gcs:` section)
- **Path convention**: `gs://{bucket}/golden-datasets/gold-v{N}.jsonl` (e.g., `gold-v1.jsonl`, `gold-v2.jsonl`)
- **Format**: JSONL, one `RAGSample`-compatible object per line
- **Upload to Phoenix**: Via existing `scripts/upload_dataset_to_phoenix.py` for interactive experiments

**Dataset categories**:
| Dataset | Purpose | Example queries |
|---------|---------|----------------|
| `gold-v1-rates` | Rate/salary domain (SQL path) | "Top 10 roles by avg rate for Senior in 2025" |
| `gold-v1-orgchart` | Org chart domain (Graph path) | "How many employees are in department X?" |
| `gold-v1-agentic` | Multi-tool queries (agent loop) | "Compare senior rates in Poland vs Germany" |
| `gold-v1-e2e` | End-to-end smoke tests | Mix of all domains |

**JSONL schema**:
```json
{
  "question": "What are the top 5 roles by average rate in 2025?",
  "expected_tool_path": "sql",
  "reference_answer": "optional ground truth",
  "tags": ["rates", "senior", "2025"],
  "version": "gold-v1"
}
```

**Affected files**:
- New: `data/golden/` directory with initial dataset files (for local dev)
- Modified: `scripts/golden_query_suite.py` (optionally load cases from JSONL instead of hardcoded)
- Potentially new: `scripts/upload_golden_to_gcs.py` (upload local golden files to GCS)
- Potentially new: `scripts/download_golden_from_gcs.py` (download golden files from GCS)

**Acceptance Criteria**:
1. Golden datasets are JSONL files with versioned naming
2. Datasets are uploadable to GCS and downloadable from GCS
3. Datasets can be uploaded to Phoenix for interactive experiments
4. `golden_query_suite.py` can load cases from JSONL files (not only hardcoded)
5. At least one initial golden dataset (`gold-v1-e2e.jsonl`) is created with the existing 15 queries

---

### REQ-8: Eval Script Project Separation

**Problem**: Eval scripts (`run_batch_evaluation.py`, `eval_full.py`, `run_model_comparison.py`) call `register_tracing()` which uses the global `OBSERVABILITY__PROJECT_NAME`. Their eval LLM calls get traced to `retrieval-agent`, mixing with agent traces.

**Solution**: Each eval script sets `os.environ.setdefault("OBSERVABILITY__PROJECT_NAME", "retrieval-agent-eval")` before calling `register_tracing()`. This:
- Defaults to `retrieval-agent-eval` when no external config exists (local dev)
- Respects `OBSERVABILITY__PROJECT_NAME` from ConfigMap/env if set (GKE)
- Requires zero Makefile changes — works automatically

**Affected files**:
- Modified: `scripts/run_batch_evaluation.py` (1 line before `register_tracing()`)
- Modified: `scripts/eval_full.py` (1 line)
- Modified: `scripts/run_model_comparison.py` (1 line)

**Acceptance Criteria**:
1. Running `uv run python scripts/run_batch_evaluation.py` traces to `retrieval-agent-eval` project
2. Setting `OBSERVABILITY__PROJECT_NAME=custom` overrides the default
3. Agent traces remain in `retrieval-agent` (no change)
4. Works identically locally and on GKE

---

## Implementation Priority

1. **REQ-8** (eval script project separation) — 1-line changes, immediate value, zero risk
2. **REQ-2** (Phoenix project separation) — foundational for clean observability
3. **REQ-1** (online eval) — largest feature, depends on REQ-2 decisions
4. **REQ-4** (per-trace metadata) — enriches traces for all other features
5. **REQ-5** (KPI tracking) — builds on REQ-4 metadata
6. **REQ-6** (quality evaluators) — formalization, mostly config
7. **REQ-7** (golden datasets) — independent, can be done in parallel
8. **REQ-3** (CI/CD quality gates) — requires golden suite working + CI/CD access

---

## Dependencies

- Requires `004-eval-infra-hardening` (centralized config, retry logic, trace filtering)
- Requires `006-remove-etag-metadata` (clean HTTP client, merged)
- Uses existing evaluation infrastructure (`EvaluatorFactory`, `MetricFactory`, `ResultLogger`, `RAGSample`)
- Uses existing observability infrastructure (`register_tracing`, `suppress_tracing`, span attributes)
- CI/CD gate integration requires access to `common-infrastructure` repo (external)

---

## Out of Scope (v1)

- **Alerting** — automated alerts when KPIs degrade (Slack/PagerDuty)
- **User feedback loop** — thumbs up/down from users as annotations
- **Cost management** — budget caps, per-department cost attribution
- **Copilot/streaming online eval** — requires AG-UI state reconstruction
- **Smart sampling** — always eval low-confidence, sample high-confidence (start with fixed rate)
- **Second TracerProvider for online eval** — use `suppress_tracing()` instead
- **Custom dashboards** — rely on Phoenix UI for v1

---

## Configuration Summary

### New: `online_eval` section in `configs/settings.yaml`
```yaml
online_eval:
  enabled: false
  sample_rate: 1.0
  phoenix_evaluators:
    - hallucination
  ragas_metrics:
    - answer_relevancy
  concurrency: 3
```

### Environment Variables
```bash
# Online eval
ONLINE_EVAL__ENABLED=true                    # Enable background eval
ONLINE_EVAL__SAMPLE_RATE=0.5                 # Evaluate 50% of queries

# Project separation (eval scripts auto-default to retrieval-agent-eval)
OBSERVABILITY__PROJECT_NAME=retrieval-agent   # Agent default (unchanged)
```

### Existing config used
- `configs/evaluation.yaml` — evaluator/metric list, acceptance gate thresholds, GCS bucket
- `configs/settings.yaml` — observability endpoint, project name
- `configs/infra.yaml` — graph limits, retry policies

---

## Success Criteria

1. Locally: start Phoenix + agent, send queries, see annotations appear on spans automatically
2. On GKE: same behavior after setting `ONLINE_EVAL__ENABLED=true` in ConfigMap
3. Eval script traces go to `retrieval-agent-eval` project (not `retrieval-agent`)
4. `make acceptance` runs quality gates and reports pass/fail
5. Golden datasets are versioned in GCS and loadable by the golden suite
6. Traces include model version, feature flags, and tool sequence as filterable attributes
7. No environment-specific code — everything controlled by env vars and config files
