# Quickstart: Multi-Hop Graph Query Robustness

**Feature**: 019-multihop-cypher-robustness
**Audience**: Implementer validating each user story locally and in CI before shipping.
**Pre-reqs**: `source .venv/bin/activate`, `CHECKPOINTER__BACKEND=memory` for pytest, AKB reachable at `KNOWLEDGE_BASE__BASE_URL` for live validation.

---

## Story 1 — Reliable multi-hop answers

**Offline validation (fast loop)**

```bash
CHECKPOINTER__BACKEND=memory \
python -m pytest tests/unit/test_graph_search.py::TestMultiHopCorpus -q
```

Expected: all valid-pattern rows pass (zero violations) and all invalid-pattern rows produce exactly one violation whose message names the broken element.

**Baseline measurement (before implementation)**

```bash
python scripts/run_graph_multihop_benchmark.py \
  --questions specs/019-multihop-cypher-robustness/benchmarks/multihop_questions.json \
  --out baseline.json
```

Produces `baseline.json` with per-question: `grounded_answer`, `hit_repair_loop`, `latency_ms`. This is the baseline SC-001 / SC-002 / SC-005 compare against.

**Post-implementation validation**

```bash
python scripts/run_graph_multihop_benchmark.py \
  --questions specs/019-multihop-cypher-robustness/benchmarks/multihop_questions.json \
  --out after.json
python scripts/compare_benchmark.py baseline.json after.json
```

Gate: `grounded_answer_rate` up by ≥ 30 pp (SC-001), `repair_loop_rate` down by ≥ 50 % (SC-002), `p50_latency_ms` down by ≥ 20 % (SC-005). If any gate fails, revisit the `_PLANNER_BASE_RULES` + few-shot examples before widening the hop cap.

**Rollback**: no feature flag needed because the envelope additions are backwards-compatible; revert the commit to fall back to single-hop behaviour.

---

## Story 2 — Validator accepts variable-length, rejects garbage

**Fast loop**

```bash
CHECKPOINTER__BACKEND=memory \
python -m pytest tests/unit/test_graph_search.py::TestVariableLengthValidation -v
CHECKPOINTER__BACKEND=memory \
python -m pytest tests/unit/test_graph_search.py::TestHopCapEnforcement -v
```

Gate: every test in both classes passes. Specifically:

- `test_variable_length_accepted_for_all_bound_forms` covers the full R1 matrix.
- `test_hop_cap_rejects_above_default` asserts `*1..6` produces one violation with cap 5.
- `test_hop_cap_env_override` asserts `RA_GRAPH_MAX_HOP_DEPTH=3` is respected.

**SC-003 corpus check**

```bash
CHECKPOINTER__BACKEND=memory \
python -m pytest tests/unit/test_graph_search.py::TestMultiHopCorpus -v
```

Gate: zero false positives, zero false negatives across the ≥ 60 curated patterns.

---

## Story 3 — Chain-aware schema rendering

**Fast loop**

```bash
CHECKPOINTER__BACKEND=memory \
python -m pytest tests/unit/test_graph_search.py::TestChainEnumeration -v
CHECKPOINTER__BACKEND=memory \
python -m pytest tests/unit/test_graph_search.py::TestSchemaContextFormatting -v
```

Gate: `Connectable Chains` section appears in the rendered schema for any `_SchemaIndex` with `rel_endpoints`, and NOT for an empty schema.

**End-to-end sanity (uses live AKB)**

```bash
python -m retrieval_agent.tools.definitions.graph.graph_search \
  --dump-schema-prompt \
  --query "trace managers up to 3 levels from Lars Bloch"
```

(Assumes a small CLI entry added during implementation — if not added, substitute an ad-hoc script that builds the schema context and prints it.)

Gate: the printed prompt includes at least one chain like `(Person)-[:MANAGES]->(Person)` and the generated `CypherPlan.references_used` enumerates a chain that matches one in the block.

---

## Regression guardrails (applied to every story)

```bash
CHECKPOINTER__BACKEND=memory \
python -m pytest tests/unit -q
ruff check src tests
pyrefly check src tests
```

Gate: all 1039 existing unit tests remain green (SC-004); ruff clean on touched files; pyrefly clean on `graph_search.py` and its tests.

**Observability spot-check**

```bash
CORRELATION_ID=test-019 \
python -m retrieval_agent.cli ask "How is the Acme engagement staffed across their three subsidiaries?"
```

Tail the structured log and confirm:

- One `graph_search_complete` event with `hop_count_max >= 2`, `used_variable_length=True` if variable-length was chosen, `declared_chains` non-empty.
- One `neo4j_search_complete` with `query_executed` populated (Batch A, already shipped in this branch).
- Zero `graph_search_hop_cap_exceeded` events unless the agent actively tried an over-cap chain (in which case a repair happens and the next attempt's event is absent).

---

## Rollback plan

All changes live in one file plus tests. Two safe rollback levels:

1. **Revert the feature commit** — single-hop behaviour is recovered and the `test_graph_search.py` regression guardrail from Story 1 proves that the output shape is byte-identical.
2. **Env-level kill-switch** — set `RA_GRAPH_MAX_HOP_DEPTH=1`; the validator will reject any variable-length or multi-hop chain. Effectively reverts to pre-feature behaviour without a deploy.

Level 2 is the ops runbook; level 1 is the engineering fallback if level 2 surfaces a new defect.
