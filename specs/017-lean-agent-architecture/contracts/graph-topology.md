# Graph Topology Contract: Lean Agent Architecture

**Branch**: `017-lean-agent-architecture` | **Date**: 2026-03-18

This document defines the node registration and edge contract for `src/retrieval_agent/graph/retrieval_graph.py` before and after the refactor. It is the source of truth for the graph shape.

## Pre-Refactor Topology (Phase 0 baseline)

```text
                          ┌─────────────────────┐
                          │ conversational_gate │◄─── entry point
                          └──────────┬──────────┘
                                     │
                     ┌───────────────┼──────────────────┐
                     │               │                  │
                     ▼               ▼                  ▼
           ┌──────────────┐   ┌──────────┐     ┌──────────────────┐
           │ direct_response│  │  planner │     │ (rare fast path) │
           └──────┬───────┘   └────┬─────┘     └────────┬─────────┘
                  │                │                    │
                  │                ▼                    │
                  │           ┌────────┐                │
                  │           │ agent  │                │
                  │           └───┬────┘                │
                  │               │                     │
                  │         ┌─────┼────┐                │
                  │         │     │    │                │
                  │         ▼     │    ▼                │
                  │    ┌─────┐    │ (direct answer)    │
                  │    │tools│    │                     │
                  │    └──┬──┘    │                     │
                  │       ▼       │                     │
                  │   ┌───────┐   │                     │
                  │   │reflect│   │                     │
                  │   └───┬───┘   │                     │
                  │       └───────┘                     │
                  │               │                     │
                  │               ▼                     │
                  │          ┌────────┐                 │
                  └─────────►│ verify │◄────────────────┘
                             └───┬────┘
                                 │
                                 ▼
                           ┌──────────┐
                           │ finalize │ (LLM call)
                           └────┬─────┘
                                │
                                ▼
                               END
```

**Node count**: 7 (conversational_gate, direct_response, planner, agent, tools, reflect, verify, finalize)
**LLM-using nodes**: 5 (gate, planner, agent, verify, finalize) — excluding direct_response which is LLM-based but on a separate fast path
**Average LLM calls per tool-using query**: 4–5

## Post-Refactor Topology (Final Lean Form)

```text
                          ┌──────────────┐
                          │ route_entry  │◄─── entry point (conditional)
                          │ (no LLM)     │
                          └──────┬───────┘
                                 │
                     ┌───────────┴────────────┐
                     │                        │
          tools == [] │                        │ tools > 0
                     ▼                        ▼
           ┌────────────────┐         ┌──────────┐
           │ direct_response│         │  agent   │◄───────┐
           │ (Haiku)        │         │ (Sonnet) │        │
           └───────┬────────┘         └────┬─────┘        │
                   │                       │              │
                   │                 ┌─────┴──────┐       │
                   │                 │            │       │
                   │               tool        final      │
                   │               calls?      answer?    │
                   │                 │            │       │
                   │                 ▼            ▼       │
                   │            ┌───────┐    ┌──────────┐ │
                   │            │ tools │    │ (end)    │ │
                   │            └───┬───┘    └────┬─────┘ │
                   │                ▼             │       │
                   │           ┌─────────┐        │       │
                   │           │ reflect │        │       │
                   │           └────┬────┘        │       │
                   │                └─────────────┼───────┘
                   │                              │
                   └─────────────┬────────────────┘
                                 │
                                 ▼
                           ┌──────────┐
                           │ finalize │ (deterministic — no LLM)
                           └────┬─────┘
                                │
                                ▼
                               END
```

**Node count**: 5 (direct_response, agent, tools, reflect, finalize) + 1 routing predicate (route_entry)
**LLM-using nodes**: 2 (direct_response, agent). Finalize is deterministic.
**Average LLM calls per tool-using query**: 2–3 (agent turn 1 + optional turn 2-3 for iterative refinement)

## Node Registration Changes

### Removed

```python
# src/retrieval_agent/graph/retrieval_graph.py — BEFORE

graph.add_node("conversational_gate", conversational_gate_node)
graph.add_node("planner", planner_node)                 # (or inline in agent)
graph.add_node("verify", verify_node)
graph.set_entry_point("conversational_gate")
graph.add_conditional_edges("conversational_gate", _route_from_gate, ...)
graph.add_edge("planner", "agent")
graph.add_conditional_edges("agent", _route_from_agent_to_verify_or_end, ...)
graph.add_edge("verify", "finalize")
```

### Retained

```python
graph.add_node("direct_response", direct_response_node)
graph.add_node("agent", agent_node)
graph.add_node("tools", tools_node)
graph.add_node("reflect", reflect_node)
graph.add_node("finalize", finalize_node)
graph.add_edge("tools", "reflect")
graph.add_edge("reflect", "agent")
graph.add_edge("direct_response", "finalize")
graph.add_edge("finalize", END)
```

### Added / Changed

```python
# Entry-point conditional (no LLM — pure predicate)
def _route_entry(state: RetrievalState) -> Literal["direct_response", "agent"]:
    return "direct_response" if not state.get("tools") else "agent"

graph.set_conditional_entry_point(_route_entry, {
    "direct_response": "direct_response",
    "agent": "agent",
})

# Agent-loop conditional
def _route_from_agent(state: RetrievalState) -> Literal["tools", "finalize"]:
    last_message = state["messages"][-1]
    return "tools" if last_message.tool_calls else "finalize"

graph.add_conditional_edges("agent", _route_from_agent, {
    "tools": "tools",
    "finalize": "finalize",
})
```

## Feature-Flag Behavior

When any of the four rollback flags is `true`, the graph compilation re-introduces the corresponding node and edges. This is done in `retrieval_graph.py` by branching on `settings.graph.planner_enabled` etc. at compile time — no runtime overhead.

```python
# Pseudocode — actual implementation in retrieval_graph.py
if settings.graph.gate_node_enabled:
    graph.add_node("conversational_gate", conversational_gate_node)
    graph.set_entry_point("conversational_gate")
    # ... restore gate edges
else:
    graph.set_conditional_entry_point(_route_entry, {...})
```

This ensures a flag flip + container restart reverts exactly one phase without touching the others.

## Edge Contract Invariants

- Every query terminates at `finalize` → `END`. No exceptions.
- `finalize` is always the last node. It writes `ExecutionMeta` and triggers cross-session memory update (Spec 016).
- `tools` and `reflect` are mutually required — reflect always follows tools, tools never go directly back to agent.
- `direct_response` never loops. It's a single-turn LLM call.
- `agent` may loop up to `max_tool_rounds` (from `infra.yaml`, default 3) via `tools → reflect → agent`.

## Invariants Enforced in Tests

- `tests/unit/graph/test_graph_compilation.py::test_no_gate_node_when_flag_off` — asserts `conversational_gate` not in compiled graph nodes.
- `tests/unit/graph/test_graph_compilation.py::test_no_verify_node_when_flag_off` — asserts `verify` not in compiled graph nodes.
- `tests/unit/graph/test_graph_compilation.py::test_entry_point_is_route_entry_when_gate_off` — asserts entry-point predicate routes to `direct_response` or `agent` only.
- `tests/integration/test_end_to_end_phases.py::test_all_flags_off_path_traces` — assertion on Phoenix traces that tool-using queries hit only `agent`, `tools`, `reflect`, `finalize` nodes.

## Downstream SSE Event Contract

The SSE event names emitted from `copilot.py` are unchanged. Downstream consumers (`glass-box-fe`, `retrieval-agent-ui`) rely on event shapes, not node names. Since all AG-UI event types (`TEXT_MESSAGE_CONTENT`, `StateSnapshotEvent`, `RUN_STARTED`, `RUN_ENDED`, etc.) remain identical, downstream code requires no changes.

The only streaming-layer change is the metadata-tag stripping filter. See `contracts/metadata-tag.md` for details.
