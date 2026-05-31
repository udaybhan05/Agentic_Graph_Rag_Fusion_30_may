# Quickstart: Lean Agent Architecture

**Branch**: `017-lean-agent-architecture` | **Date**: 2026-03-18

## Prerequisites

1. Development environment set up (`uv sync` completed).
2. `GOOGLE_CLOUD_PROJECT` and Anthropic credentials configured (existing project setup).
3. A running local stack: `make docker-dev` (mock KB) or `make agent-real` (real KB).
4. Baseline metrics captured from current `main` (Phase 0 — see below).

## Feature Flags

All four removals are gated behind config flags in `configs/infra.yaml`. Default values match the final (lean) architecture. Flip any flag to `true` to revert that phase independently. Requires container restart.

```yaml
graph:
  planner_enabled: false            # Phase 1 — set true to restore planner node
  verify_node_enabled: false        # Phase 2 — set true to restore verify node
  gate_node_enabled: false          # Phase 3 — set true to restore conversational_gate
  finalize_llm_confidence: false    # Phase 4 — set true to restore finalize LLM call
```

## Phase 0 — Baseline Capture (do this first)

```bash
# 1. Run golden suite on main
uv run pytest tests/golden/ -v --tb=short | tee baseline_golden.log

# 2. Capture Phoenix evaluations for last 24h
uv run python scripts/run_batch_evaluation.py \
  --hours 24 \
  --evaluators hallucination,qa,relevance \
  --metrics faithfulness,answer_relevancy \
  --output-file baseline_phoenix.json

# 3. Capture LLM-call-per-query average from Phoenix traces
uv run python scripts/check_routing.py --sample 50 > baseline_llm_calls.txt
```

Record results alongside the eval run they came from (see `make per-surface-eval-matrix`, which emits `tests/golden/results/<timestamp>/latency_analysis.md`).

## Phase 1 — Remove Planner Node

### Enable

```bash
# In configs/infra.yaml:
#   graph.planner_enabled: false    # already the default after Phase 1 merge
```

### Validate

```bash
# Golden suite
uv run pytest tests/golden/ -v

# Tool selection accuracy
uv run pytest tests/golden/ -k "test_tool_selection" -v

# Latency smoke test
uv run python scripts/benchmark.py --queries 20 --concurrency 4
```

### Rollback

```yaml
graph:
  planner_enabled: true
```

Restart the container. Planner node re-activates; baseline behavior returns.

## Phase 2 — Remove Verify Node

### Enable

```bash
# In configs/infra.yaml:
#   graph.verify_node_enabled: false    # already the default after Phase 2 merge
```

### Validate

```bash
# Hallucination/QA must not regress
uv run python scripts/run_batch_evaluation.py \
  --hours 2 \
  --evaluators hallucination,qa \
  --metrics faithfulness

# Agent metadata emission rate
uv run python scripts/check_routing.py --sample 100 --check-metadata

# Final-answer-review behavior (hand-review 20 traces in Phoenix UI)
open http://localhost:6006
```

### Rollback

```yaml
graph:
  verify_node_enabled: true
```

## Phase 3 — Remove Conversational Gate

### Enable

```bash
# In configs/infra.yaml:
#   graph.gate_node_enabled: false    # already the default after Phase 3 merge
```

### Validate

```bash
# Conversational-grounding goldens
uv run pytest tests/golden/ -k "conversational_grounding" -v

# Diverse query coverage (creative, summarize, no-data)
uv run pytest tests/golden/ -k "diverse_query_coverage" -v

# Greeting-path latency (accepted +2s regression)
uv run python scripts/benchmark.py --queries "hello,hi,good morning" --measure p95

# Creative task correctness (Christian's feedback)
curl -X POST http://localhost:8001/api/internal/query \
  -H "Content-Type: application/json" \
  -H "X-Correlation-ID: test-creative-$(date +%s)" \
  -d '{"query": "Create a PM persona for a FinTech startup"}'
```

Verify no tool calls in the trace.

### Rollback

```yaml
graph:
  gate_node_enabled: true
```

## Phase 4 — Make Finalize Deterministic

### Enable

```bash
# In configs/infra.yaml:
#   graph.finalize_llm_confidence: false    # already the default after Phase 4 merge
```

### Validate

```bash
# Metadata parsing unit tests
uv run pytest tests/unit/graph/test_finalize_deterministic.py -v

# Streaming filter unit tests
uv run pytest tests/unit/graph/test_streaming_filter.py -v

# Live smoke — confirm no raw XML reaches the stream
curl -N -X POST http://localhost:8001/api/internal/query/stream \
  -H "Content-Type: application/json" \
  -H "X-Correlation-ID: test-stream-$(date +%s)" \
  -d '{"query": "List our Java developers in NL"}' | grep -c "agent_metadata"
# Expected: 0
```

### Rollback

```yaml
graph:
  finalize_llm_confidence: true
```

## End-to-End Verification (all flags off — final state)

```bash
# Golden suite
uv run pytest tests/golden/ -v

# Feature-flag matrix
uv run pytest tests/integration/test_end_to_end_phases.py -v

# Latency benchmark (runs matrix + Vertex rubric + latency analysis end-to-end)
make per-surface-eval-matrix
# Output: tests/golden/results/<timestamp>/latency_analysis.md
```

**Success criteria** (from spec):

- P50 latency for substantive queries: ≥50% reduction vs Phase 0 baseline.
- P95 latency for substantive queries: ≥40% reduction vs Phase 0 baseline.
- Hallucination rate: ≤ baseline.
- QA score: ≥ baseline.
- Greeting latency regression: ≤ +2s P95.
- Creative-task tool-call rate: 0%.

## Progressive Rollout (Production)

Once all four phases pass in staging:

1. Canary rollout — 5% traffic for 24h. Monitor:
   - Phoenix hallucination rate
   - P95 latency
   - `agent_metadata_missing_total` counter
   - Error rate
2. Expand to 25%, 50%, 100% over 5 days if metrics hold.
3. Auto-rollback trigger: hallucination rate +10% OR P95 regression OR error rate +0.5%.
4. After 2 weeks stable at 100%, Phase 5 cleanup removes feature flag plumbing.

## Troubleshooting

| Symptom | Likely Cause | Check |
|---------|--------------|-------|
| `confidence="unknown"` on most queries | Agent not emitting `<agent_metadata>` | `agent_metadata_missing_total` counter; reinforce `<final_answer_format>` wording |
| Raw `<agent_metadata>` visible in UI | SSE filter not applied | Verify `_strip_agent_metadata` called on `TEXT_MESSAGE_CONTENT` emitters |
| Short-message queries misinterpreted | `<conversational_grounding>` block missing/weak | Run `conversational_grounding.yaml` goldens; inspect agent system prompt at runtime |
| Creative tasks still triggering tools | `<tool_policy>` creative-task guidance weak | Run `diverse_query_coverage.yaml` goldens; tune the `<tool_policy>` wording |
| Latency unchanged after Phase 1 | Planner still running | Confirm `graph.planner_enabled=false`; restart container |
| Rollback doesn't take effect | Container not restarted | Feature flags are read at startup; `docker compose restart retrieval-agent` |
