# Lane Enforced-Mode Smoke Sweep (20260421T074002Z)

**Spec**: [020 tool-lane selection](../spec.md)
**Agent model**: `vertex_ai/claude-sonnet-4-6`
**Probes**: 1 back-to-back under flag=disabled and flag=enforced

Compresses the ≥5-day `guided` + `enforced` observation windows into
a batch of real end-to-end runs. Same probe is driven through the
full graph twice with different operational flags; we diff the
paradigm set actually called, the verifier decision, and the final-
answer shape.

## Headline — paradigm-coverage lift

| flag_state | paradigm match | short_circuits | recovery failures | p50 latency | p95 latency | errors |
|---|---|---|---|---|---|---|
| disabled | 0/0 = 0% | 0 | 0 | 0ms | 0ms | 1 |
| enforced | 0/0 = 0% | 0 | 0 | 0ms | 0ms | 1 |

**Lift (enforced − disabled)**: +0.0 pp

## Per-probe comparison

| probe | expected | flag=disabled → paradigms | flag=enforced → paradigms | verifier action (enforced) |
|---|---|---|---|---|
| p01 | HYBRID | ERR | ERR | — |

## Probe queries

- **p01** (HYBRID): `Any recent news about emagine this quarter?`

## Errors

- [p01/disabled] AttributeError: <module 'retrieval_agent.graph.nodes.tool_node' from '/Users/anmoljaiswal_m4pro/Documents/azure_repos/langgraph-retrieval-agents/src/retrieval_agent/graph/nodes/tool_node.py'> does not have the attribute 'get_graph_config'
- [p01/enforced] AttributeError: <module 'retrieval_agent.graph.nodes.tool_node' from '/Users/anmoljaiswal_m4pro/Documents/azure_repos/langgraph-retrieval-agents/src/retrieval_agent/graph/nodes/tool_node.py'> does not have the attribute 'get_graph_config'

## Interpretation

- **Paradigm-match rate under `enforced`** is the headline metric. A
  meaningful lift over `disabled` is the green light for guided → enforced.
- **Short-circuits > 0** on `enforced` are expected on HYBRID probes
  when the agent queues only one paradigm; the recovery round should
  add the missing one. `hybrid_recovery_failed` counts the cases
  where it didn't — those are real misses, not expected churn.
- **p95 latency delta** matters: ≥15% regression is the rollback
  trigger in rollout.md. Short-circuit + recovery should roughly
  cost one extra agent LLM call (+2-4s).
- **Errors** on `enforced` not present on `disabled` indicate a wiring
  bug — investigate before any rollout.
