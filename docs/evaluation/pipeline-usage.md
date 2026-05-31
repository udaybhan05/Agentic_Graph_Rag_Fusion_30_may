# RAG Evaluation Pipeline Usage Guide

This guide covers the complete workflow for evaluating your RAG agent using Phoenix evaluators and RAGAS metrics.

## Overview

The evaluation pipeline has three main workflows:

```mermaid
flowchart LR
    subgraph A["Workflow A — Batch (live traces)"]
        A1[(Phoenix traces)] --> A2[TraceFetcher]
        A2 --> A3[Evaluators + Metrics]
        A3 --> A4[(Phoenix annotations)]
    end

    subgraph B["Workflow B — Model comparison (A/B)"]
        B1[Gold dataset] --> B2[Query each model]
        B2 --> B3[Evaluate responses]
        B3 --> B4[(Phoenix annotations + report)]
    end

    subgraph C["Workflow C — Per-surface (offline golden set)"]
        C1["tests/golden/judge_golden.yaml / + live agent"] --> C2["5 surfaces: / gate · agent_tool_decision / analyze_and_plan · self_report · judge_grounding"]
        C2 --> C3[Per-surface rubrics]
        C3 --> C4["Markdown reports / tests/golden/results/<timestamp>/"]
    end

    style A fill:#eff6ff,stroke:#2563eb,color:#1e3a5f
    style B fill:#ecfdf5,stroke:#059669,color:#064e3b
    style C fill:#fef3c7,stroke:#d97706,color:#78350f
```

Entry points:

| Workflow | Runner | Make wrapper |
|---|---|---|
| A — batch | `scripts/run_batch_evaluation.py` | `make eval-traces` |
| B — model compare | `scripts/run_model_comparison.py` | `make compare-models` |
| C — per-surface | `scripts/run_per_surface_eval.py` | `make per-surface-eval` |
| C — Vertex twin | `scripts/run_vertex_eval.py` | `make vertex-eval` |
| Combined orchestrator | `scripts/eval_full.py --with-surfaces` | `make eval-full` |

## Architecture

```mermaid
flowchart LR
    subgraph Core["Core"]
        C1[config.py]
        C2[data_model.py]
        C3[retry.py]
        C4[workflow_state.py]
    end

    subgraph Flow["Batch flow"]
        F1[TraceFetcher]
        F2[BatchRunner]
        F3[ResultLogger]
    end

    subgraph Eval["Evaluators — Phoenix LLM-as-Judge"]
        E1[hallucination]
        E2[qa]
        E3[relevance]
    end

    subgraph Metrics["Metrics — RAGAS"]
        M1[faithfulness]
        M2[answer_relevancy]
        M3[context_precision]
        M4[context_recall]
        M5[batch_evaluate]
    end

    subgraph Compare["Model comparison"]
        MC1[model_comparison.py]
        MC2[comparison_report.py]
    end

    F1 --> F2
    F2 --> Eval
    F2 --> Metrics
    Eval --> F3
    Metrics --> F3

    style Core fill:#eff6ff,stroke:#2563eb,color:#1e3a5f
    style Flow fill:#faf5ff,stroke:#7c3aed,color:#4c1d95
    style Eval fill:#ecfdf5,stroke:#059669,color:#064e3b
    style Metrics fill:#fff7ed,stroke:#c2410c,color:#7c2d12
    style Compare fill:#fef3c7,stroke:#d97706,color:#78350f
```

Files: `src/retrieval_agent/evaluation/{config,data_model,retry,workflow_state}.py` · `{batch_runner,trace_fetcher,result_logger}.py` · `evaluators/` · `metrics/` · `{model_comparison,comparison_report}.py`.

## Prerequisites

- Phoenix running: `make phoenix-up` (http://localhost:6006)
- RAG agent running: `make agent-real`
- Environment variables configured in `.env`
- At least a few traces in Phoenix from recent queries

## Workflow A: Batch Evaluation (Live Traces)

Evaluates live RAG traces from Phoenix with both Phoenix LLM-as-Judge evaluators and RAGAS metrics. Annotations are logged back to Phoenix and visible on the dashboard.

### Quick Start

```bash
# 1. Ensure Phoenix + agent are running
make phoenix-up
make agent-real

# 2. Generate some traces (if none exist)
python scripts/chat.py --url "http://localhost:${AGENT_PORT:-8001}"
# Ask: "What billing plans are available?"
# Ask: "Tell me about the enterprise plan"
# Ask: "Hello"  (tests direct response path)

# 3. Dry run — verify traces are found
uv run python scripts/run_batch_evaluation.py --dry-run --hours 1

# 4. Full evaluation — run all 5 annotation types
uv run python scripts/run_batch_evaluation.py \
  --hours 1 \
  --evaluators hallucination,qa,relevance \
  --metrics faithfulness,answer_relevancy

# 5. View results at http://localhost:6006/projects/retrieval-agent
```

### CLI Options

```bash
uv run python scripts/run_batch_evaluation.py [OPTIONS]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--hours` | `24` | Time window to fetch traces from |
| `--project` | `retrieval-agent` | Phoenix project name |
| `--evaluators` | `hallucination,qa,relevance` | Comma-separated Phoenix evaluators |
| `--metrics` | `faithfulness,answer_relevancy` | Comma-separated RAGAS metrics |
| `--concurrency` | `10` | Max concurrent evaluations |
| `--model` | `$LLM_MODEL` or `vertex_ai/gemini-2.5-flash` | LLM for evaluations |
| `--temperature` | `0.0` | Temperature (0.0 = deterministic) |
| `--dry-run` | `false` | Count traces without running evaluations |

### Available Evaluators (Phoenix LLM-as-Judge)

| Evaluator | Requires Contexts | Output | Description |
|-----------|-------------------|--------|-------------|
| `hallucination` | Yes | score + "factual"/"hallucinated" label | Is the answer grounded in retrieved context? |
| `qa` | Yes | score + "correct"/"incorrect" label | Is the answer correct given the context? |
| `relevance` | Yes | score + "relevant"/"irrelevant" label | Is the answer relevant to the question? |

All three evaluators are **skipped** for traces without retrieved contexts (e.g., direct-response greetings). This is expected behavior.

### Available Metrics (RAGAS)

| Metric | Requires Contexts | Requires Reference | Description |
|--------|-------------------|--------------------|-------------|
| `faithfulness` | Yes | No | Are claims in the answer supported by context? (0.0-1.0) |
| `answer_relevancy` | No | No | Does the answer address the question? (0.0-1.0) |
| `context_precision` | Yes | Yes | Is relevant context ranked higher? (0.0-1.0) |
| `context_recall` | Yes | Yes | Is ground truth covered by context? (0.0-1.0) |

`answer_relevancy` works on all traces (only needs question + answer). `faithfulness` is skipped when no contexts are available. `context_precision` and `context_recall` require a reference answer and are used in experiment workflows.

### How It Works

1. **TraceFetcher** queries Phoenix for root spans in the time window
2. Deduplicates traces (root spans + LangGraph internal spans may produce duplicates)
3. Extracts `retrieved_contexts` from child spans (both `TOOL` and `RETRIEVER` span kinds)
4. Filters out health-check traces and short answers (< 10 chars)
5. Converts each trace to a `RAGSample` (question, answer, contexts, span_id)
6. **BatchRunner** runs evaluators and metrics concurrently with retry
7. **ResultLogger** logs annotations to Phoenix targeting the root span ID
8. Annotations appear on the Phoenix dashboard under each trace's root span

### Annotation Metadata

Each annotation logged to Phoenix includes metadata:

| Field | Description |
|-------|-------------|
| `display_name` | Human-readable evaluator/metric name |
| `score_interpretation` | How to interpret the score (e.g., "1.0 = fully faithful") |
| `model_used` | LLM model used for evaluation |
| `latency_ms` | Evaluation execution time |
| `evaluated_at` | ISO timestamp of evaluation |

### Viewing Results on Phoenix Dashboard

1. Open http://localhost:6006
2. Navigate to the project (default: "retrieval-agent")
3. Click on any recent trace's root span
4. The **Annotations** column shows entries for each evaluator/metric that ran
5. Click any annotation to see metadata (model, latency, explanation)

## Workflow B: Model Comparison

Compare multiple LLM models on the same dataset by querying the RAG agent with each model and scoring the responses.

### How It Works

1. Loads a gold dataset (questions + optional expected answers)
2. For each model, sends queries to the RAG agent at `POST /api/internal/query`
3. Captures the `X-Trace-ID` response header from the agent for trace correlation
4. Evaluates responses with RAGAS metrics
5. Logs annotations to Phoenix using real span IDs (not synthetic indices)
6. Generates a comparison report

### Trace ID Correlation

The query endpoint (`/api/internal/query`) returns an `X-Trace-ID` response header containing the Phoenix span ID. The model comparison workflow captures this and uses it to log annotations to the correct Phoenix spans, making evaluation results visible alongside the original traces.

### Configuration

Model comparison settings are in `configs/evaluation.yaml`:

```yaml
models:
  generation:
    - "vertex_ai/gemini-2.5-flash"
    - "gpt-4o"
    - "claude-3-5-sonnet"
  judge: "vertex_ai/gemini-2.5-pro"
```

## Configuration Reference

### configs/evaluation.yaml

The full configuration file controls all evaluation behavior:

```yaml
pipeline:
  model: "vertex_ai/gemini-2.5-flash"          # LLM for evaluators
  embedding_model: "vertex_ai/gemini-embedding-001"  # For AnswerRelevancy
  embedding_dimensions: 1536
  temperature: 0.0                               # Deterministic evals
  concurrency: 10                                 # Max parallel evaluations
  timeout_seconds: 120                            # Per-evaluation timeout

  retry:
    max_attempts: 3
    initial_interval_seconds: 1.0
    backoff_factor: 2.0
    max_interval_seconds: 30.0
    jitter: true

  trace_fetcher:
    default_limit: 1000                           # Max traces per fetch
    page_size: 100                                # Pagination size
    min_answer_length: 10                         # Filter short answers
    required_span_kinds: []                       # Accept all span kinds
    exclude_status: ["ERROR"]                     # Skip errored traces
    health_check_patterns: ["ping", "health", "healthcheck"]

metrics:
  ragas:
    - "faithfulness"
    - "answer_relevancy"
  phoenix:
    - "hallucination"
    - "qa"
    - "relevance"
```

### Environment Variable Overrides

```bash
LLM_MODEL=vertex_ai/gemini-2.5-flash        # → pipeline.model
EMBEDDING_MODEL_EVALUATION=...                # → pipeline.embedding_model
PIPELINE__CONCURRENCY=20                      # → pipeline.concurrency
PIPELINE__RETRY__MAX_ATTEMPTS=5               # → pipeline.retry.max_attempts
OBSERVABILITY__ENDPOINT=http://localhost:6006/v1/traces
OBSERVABILITY__PROJECT_NAME=retrieval-agent
GOOGLE_CLOUD_PROJECT=your-project
GOOGLE_CLOUD_LOCATION=europe-west4
```

Access in code: `get_eval_settings()` returns a cached `EvalSettings` singleton.

## Synthetic Dataset Pipeline

For creating gold datasets from scratch (when no ground truth exists):

```
1. Generate    →  2. Curate    →  3. Upload    →  4. Experiment  →  5. Analyze
   (silver)        (gold)          (Phoenix)       (evaluate)        (results)
```

### Stage 1: Generate Synthetic Dataset

```bash
uv run python scripts/generate_synthetic_dataset.py \
  --documents data/documents \
  --output data/silver/generated.jsonl \
  --count 100
```

### Stage 2: Curate with LLM

```bash
uv run python scripts/curate_dataset_llm.py --threshold 0.6
```

### Stage 3: Upload to Phoenix

```bash
uv run python scripts/upload_dataset_to_phoenix.py --name gold-v1
```

### Stage 4: Run Experiment

```bash
uv run python scripts/run_experiment.py --dataset gold-v1
```

View results at http://localhost:6006/experiments

## Workflow C: Per-Surface Evaluation (offline golden set)

Run rubric-based evaluators against the **five LLM-driven surfaces** (`conversational_gate`, `agent_tool_decision`, `analyze_and_plan`, `finalize_self_report`, `judge_grounding`) using a hand-curated golden set.

```bash
# Defaults (models + effort from tests/golden/judge_golden.yaml):
make per-surface-eval

# Single surface / model:
make per-surface-eval-single SURFACE=conversational_gate MODEL=vertex_ai/gemini-2.5-flash

# Full matrix (every surface × every configured model × every effort level):
make per-surface-eval-matrix CONCURRENCY=120

# Vertex AI twin (PointwiseMetric-based):
make vertex-eval

# End-to-end orchestrator (includes per-surface + vertex when flagged):
uv run python scripts/eval_full.py --with-surfaces
```

Outputs land in `tests/golden/results/<timestamp>/`:
- `raw_results.json` — per-case verdicts
- `summaries.json` — aggregated metrics
- Markdown reports: per-surface/effort, consolidated, LLM-as-judge narrative

The runner enforces `CHECKPOINTER__BACKEND=memory` so the eval harness never pollutes the production checkpoint store. See `specs/017-lean-agent-architecture/baseline/024_eval_matrix_port.md` for the rubric definitions and harvest logic.

## Workflow D: Agentic Acceptance Gates

Use the acceptance runner to validate release-readiness against configured gates
(quality pass ratio, latency, and confidence coverage).

```bash
uv run python scripts/run_agentic_acceptance.py \
  --lra-base-url http://localhost:8005 \
  --sql-url http://localhost:8000/api/v1/retrieval/sql-search \
  --timeout-seconds 25
```

Key behavior:
- LRA timeouts are tracked as latency misses (`SLOW`) rather than hard quality failures.
- SQL unsupported-shape responses are excluded from quality pass ratio calculations.
- Confidence coverage is measured from metadata emitted by `/api/internal/query`.

## Key Metrics to Monitor

| Metric | Good | Warning | Action |
|--------|------|---------|--------|
| `hallucination` | 0 (factual) | >0 | Ground answers in retrieved context |
| `qa` | >0.8 | <0.6 | Improve retrieval quality |
| `relevance` | >0.8 | <0.6 | Tune routing and query enrichment |
| `faithfulness` | >0.8 | <0.6 | Reduce claims not supported by context |
| `answer_relevancy` | >0.7 | <0.5 | Improve generation prompt |

## Troubleshooting

| Symptom | Likely Cause | Fix |
|---------|-------------|-----|
| "No traces found" | Wrong time window or project name | Widen `--hours` or check `--project` |
| "Batch evaluation failed" | Phoenix not running | Run `make phoenix-up` first |
| 0 successful evaluations | All traces filtered out | Check `min_answer_length` in config |
| Annotations missing on dashboard | Wrong project name | Verify `OBSERVABILITY__PROJECT_NAME` env var |
| hallucination/qa/relevance skipped | No retrieved contexts | Expected for direct-response traces (greetings) |
| faithfulness skipped | No retrieved contexts | Expected; `answer_relevancy` still runs |
| Model comparison 404 | Stale endpoint | Agent must expose `POST /api/internal/query` |
| Model comparison annotations missing | No X-Trace-ID header | Restart agent to pick up query.py changes |

## File Structure

```
scripts/
├── run_batch_evaluation.py          # CLI for batch evaluation
├── generate_synthetic_dataset.py    # Stage 1: synthetic data
├── curate_dataset_llm.py            # Stage 2: LLM curation
├── upload_dataset_to_phoenix.py     # Stage 3: upload to Phoenix
├── run_experiment.py                # Stage 4: experiment runner
└── chat.py                          # Interactive chat (generate traces)

configs/
└── evaluation.yaml                  # All evaluation configuration

src/retrieval_agent/evaluation/      # Core evaluation module
  (see Architecture section above)

tests/unit/
└── test_eval_full.py                # Unit tests for evaluation pipeline
```
