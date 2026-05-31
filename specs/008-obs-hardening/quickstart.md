# Developer Quickstart: Observability Platform Hardening

**Branch**: `008-obs-hardening`

---

## Running Unit Tests

```bash
# Run all unit tests (no services needed)
make test

# Run specific new test files
pytest tests/unit/test_url_utils.py -v
pytest tests/unit/test_context_utils.py -v
pytest tests/unit/test_health_filter.py -v
pytest tests/unit/test_golden_gates.py -v
pytest tests/unit/test_eval_lra_direct.py -v
pytest tests/unit/test_scoring.py -v
```

---

## Verifying Span Attributes (Manual)

1. Start Phoenix: `make phoenix-up`
2. Start agent: `make agent-real`
3. Submit a query: `make query`
4. Open Phoenix at `http://localhost:6006`
5. Click the finalize span on any trace
6. Verify these attributes are present:
   - `retrieval_agent.execution.total_latency_ms`
   - `retrieval_agent.execution.retrieval_latency_ms`
   - `retrieval_agent.execution.generation_latency_ms`
   - `retrieval_agent.execution.input_tokens`
   - `retrieval_agent.execution.output_tokens`
   - `retrieval_agent.execution.confidence_score`
   - `retrieval_agent.execution.tool_error_count`
   - `retrieval_agent.execution.llm_timeout_occurred`
7. Verify agent span has `retrieval_agent.feature.model_driven_planner_enabled`

---

## Verifying Annotation Writes (Manual)

1. Start Phoenix + agent
2. Run batch eval: `python scripts/run_batch_evaluation.py --hours 1`
3. In Phoenix, open a trace, click "Evaluations" tab
4. All five metric types should appear: `hallucination`, `qa`, `relevance`, `faithfulness`, `answer_relevancy`

---

## Verifying No Eval Spans in Production Project (Manual)

1. Submit a query (triggers online eval)
2. In Phoenix, open the `retrieval-agent` project
3. Filter spans by name `log_results_batch` — should return zero results

---

## Running the Golden Suite

```bash
# With gate enforcement (new behavior)
make golden-suite

# Expect exit 0 if all pass, exit 1 with gate message if any gate fails
```

---

## Key Files Changed

| File | FRs |
|------|-----|
| `src/retrieval_agent/observability/url_utils.py` | FR-002 |
| `src/retrieval_agent/evaluation/context_utils.py` | FR-012 |
| `src/retrieval_agent/observability/scoring.py` | FR-001, FR-002, FR-003, FR-004 |
| `src/retrieval_agent/observability/decorators.py` | FR-005, FR-020 |
| `src/retrieval_agent/observability/__init__.py` | FR-005 |
| `src/retrieval_agent/graph/nodes/finalize.py` | FR-006, FR-007, FR-008, FR-009, FR-011, FR-025, FR-026 |
| `src/retrieval_agent/graph/nodes/agent.py` | FR-010, FR-026 |
| `src/retrieval_agent/graph/state.py` | FR-026 |
| `src/retrieval_agent/evaluation/trace_fetcher.py` | FR-002, FR-012, FR-014, FR-019 |
| `src/retrieval_agent/evaluation/online.py` | FR-012, FR-013, FR-021, FR-022, FR-024 |
| `src/retrieval_agent/evaluation/config.py` | FR-017, FR-023 |
| `src/retrieval_agent/core/config.py` | FR-024 |
| `scripts/golden_query_suite.py` | FR-015, FR-016, FR-023 |
| `scripts/run_batch_evaluation.py` | FR-023 |
| `CLAUDE.md` | FR-018 |
