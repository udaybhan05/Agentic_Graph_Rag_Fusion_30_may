# Quickstart: Observability & Evaluation Platform

**Feature**: 007-observability-eval-platform
**Date**: 2026-04-03

## Prerequisites

- Python 3.13+
- `uv` package manager installed
- Phoenix running locally (`make phoenix-up`)
- Agent running locally (`make agent-real` or `make docker-dev`)

## 1. Enable Background Evaluation

Set the environment variable before starting the agent:

```bash
export ONLINE_EVAL__ENABLED=true
```

Or add to `.env`:

```
ONLINE_EVAL__ENABLED=true
```

Start the agent and send a query:

```bash
make agent-real

# In another terminal:
make query
```

Open Phoenix (http://localhost:6006) and check the agent trace — you should see hallucination and answer_relevancy annotations on the root span within ~15 seconds.

### Adjust Sampling

To evaluate only 50% of queries:

```bash
export ONLINE_EVAL__SAMPLE_RATE=0.5
```

### Add More Evaluators

Edit `configs/settings.yaml`:

```yaml
online_eval:
  enabled: true
  phoenix_evaluators:
    - hallucination
    - qa
  ragas_metrics:
    - answer_relevancy
    - faithfulness
```

## 2. Verify Trace Separation

Run batch evaluation and check that traces go to the correct project:

```bash
# Run batch eval
uv run python scripts/run_batch_evaluation.py --hours 1

# In Phoenix, switch to the "retrieval-agent-eval" project
# Verify eval LLM calls appear there, NOT in "retrieval-agent"
```

## 3. Check Trace Metadata

Send a query and inspect the trace in Phoenix:

```bash
make query
```

In Phoenix, find the trace and verify these attributes are present:
- `retrieval_agent.model.generation` — the LLM model used
- `retrieval_agent.feature.max_tool_rounds` — tool iteration budget
- `retrieval_agent.execution.tool_sequence` — ordered list of tools called
- `retrieval_agent.config.prompt_hash` — system prompt version

## 4. Run Quality Gates

```bash
# Run acceptance gates locally
make acceptance
```

Expected output:
```
[PREFLIGHT] LLM health check ... OK
[GATE 1/3] Golden suite pass ratio: 15/15 (100%) >= 100% ... PASS
[GATE 2/3] LRA p95 latency: 8234ms <= 15000ms ... PASS
[GATE 3/3] Confidence coverage: 87% >= 80% ... PASS

All gates passed.
```

## 5. Work with Golden Datasets

### Load from file instead of hardcoded queries

```bash
# Run golden suite with a dataset file
uv run python scripts/golden_query_suite.py --dataset data/golden/gold-v1-e2e.jsonl
```

### Upload to GCS

```bash
uv run python scripts/upload_golden_to_gcs.py data/golden/gold-v1-e2e.jsonl
```

### Download from GCS

```bash
uv run python scripts/download_golden_from_gcs.py gold-v1-e2e.jsonl
```

### Upload to Phoenix for experiments

```bash
uv run python scripts/upload_dataset_to_phoenix.py --file data/golden/gold-v1-e2e.jsonl --name "gold-v1-e2e"
```

## Configuration Reference

| Setting | Env Var | Default | Description |
|---------|---------|---------|-------------|
| Online eval enabled | `ONLINE_EVAL__ENABLED` | `false` | Enable background evaluation |
| Sample rate | `ONLINE_EVAL__SAMPLE_RATE` | `1.0` | Fraction of queries to evaluate |
| Phoenix evaluators | `ONLINE_EVAL__PHOENIX_EVALUATORS` | `["hallucination"]` | Evaluators for online eval |
| RAGAS metrics | `ONLINE_EVAL__RAGAS_METRICS` | `["answer_relevancy"]` | Metrics for online eval |
| Eval concurrency | `ONLINE_EVAL__CONCURRENCY` | `3` | Max concurrent eval calls per query |
| Eval project name | `OBSERVABILITY__PROJECT_NAME` | `retrieval-agent` (agent) / `retrieval-agent-eval` (scripts) | Phoenix project routing |

## Troubleshooting

**No annotations appearing?**
1. Check `ONLINE_EVAL__ENABLED=true` is set
2. Check Phoenix is running: `make phoenix-status`
3. Check agent logs for `online_eval_complete` or `online_eval_failed` events
4. Check `ONLINE_EVAL__SAMPLE_RATE` is > 0.0

**Eval traces in agent project?**
1. For online eval: should never happen (uses `suppress_tracing()`)
2. For batch eval: check that the eval script sets `OBSERVABILITY__PROJECT_NAME` before `register_tracing()`

**Quality gates failing?**
1. Check LLM connectivity: `make health-full`
2. Check golden suite directly: `make golden-suite`
3. Check thresholds in `configs/evaluation.yaml` → `acceptance_gates:`
