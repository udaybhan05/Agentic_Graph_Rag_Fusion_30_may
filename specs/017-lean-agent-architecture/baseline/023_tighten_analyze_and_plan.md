# 023 — Tighten `analyze_and_plan` docstring to a selective primitive

Builds on [022_first_principles_clarification](./022_first_principles_clarification.md).

## Problem

The pre-existing docstring for the zero-cost `analyze_and_plan` tool
opened with **"REQUIRED: Call this tool after every tool round …"**.
That framing conflicted with two later-arriving deterministic pieces of
the graph:

1.  `reflect_node` (Spec 017): already injects a structured
    `[CHECKPOINT — Round X/Y]` system message after every tool round,
    with tool statuses, gaps, fallback suggestions, repeated-source
    warnings, and budget state.
2.  `<tool_policy>` post-tool commitment (021/022): after a tool round
    with non-empty sources, the next assistant turn MUST synthesise an
    answer, not emit another planning-style tool call.

The imperative "call me every round" framing pushed the model into
waste shapes: 38 of 160 historical tool-using finalize spans (≈ 24%)
used `analyze_and_plan`, and of those, 12 were waste shapes
(`['single_tool', 'analyze_and_plan']` ritual, aap-heavy, or ending on
aap as a stall) vs 22 legitimate multi-source uses. i.e. roughly 1 in 3
calls was dead weight.

## Fix

Rewrote both docstrings in `src/retrieval_agent/tools/definitions/utility/think.py`:

- **Module docstring**: repositioned the tool as a "selective
  strategic-reasoning primitive" rather than a per-round ritual.
  Notes that the deterministic reflect checkpoint already covers the
  summariser role every round, so `analyze_and_plan` is for cases the
  checkpoint alone cannot resolve.
- **`@tool("analyze_and_plan")` description** (the only part the LLM
  sees): rewrote around three sections — *Call it when* (four concrete
  triggers: cross-source conflict, partial-success branching, last-round
  allocation, wide fan-out), *Skip it when* (three anti-triggers), and
  *Never use it as a stall* (forbids ending a turn on `analyze_and_plan`
  and clarifies it is not a substitute for synthesis or
  `request_clarification`).

## Validation

### Unit tests (guard)

Added `tests/unit/test_analyze_and_plan_description.py` with five
regression-guard assertions:

1. Description does not reintroduce imperative `REQUIRED: …` framing.
2. Description has explicit **Call it when** and **Skip it when**
   sections.
3. Description explicitly forbids stall use ("never use it as a stall",
   "not a substitute for the final answer", "do not close a turn with
   `analyze_and_plan`").
4. Tool remains in `graph.zero_cost_tools` (so the "last round" advice
   in the trigger list doesn't burn real budget).
5. The binding name `analyze_and_plan` is unchanged (trace compat).

`13/13` prompt+description tests pass (5 new + 8 existing
`test_agent_attrs.py`). Broader adjacent sweep:
`69/69` in `test_agent_attrs + test_analyze_and_plan_description +
test_finalize + test_finalize_attrs + test_finalize_parallel_judge +
test_conversational_gate`.

### End-to-end replay on rebuilt container

After a clean Docker rebuild and a `DELETE FROM checkpoints WHERE
thread_id LIKE 'replay-%' OR 'clarif-%' OR 'fp-probe%'` to remove 146
prior thread rows + 468 `checkpoint_writes` rows, we ran the same 8
replay queries sequentially (`/tmp/replay/queries.json`).

User-visible outcomes: all 8 answered correctly, all with
`grounding=fully_grounded` or `not_applicable`, 7 × `tool_rounds=1`,
1 × conversational greeting, no 5xx, no `request_clarification`
escapes. (`.meta` files in `/tmp/replay/replay-*.meta`.)

### Phoenix span audit

`/tmp/replay/audit_analyze_and_plan.py` resolves the `X-Trace-ID`
header (16-hex HTTP-span id) to the full Phoenix trace and reads
`retrieval_agent.execution.tool_sequence` from the `finalize` span.

| Metric | Historical (319 finalize spans, 160 tool-using) | Post-tightening (8 replays, 7 tool-using) |
| --- | --- | --- |
| Traces with `analyze_and_plan` | 38 / 160 = **23.8 %** | 0 / 7 = **0 %** |
| Traces **ending** on `analyze_and_plan` (stall) | **7** | **0** |
| Waste shapes (`single+aap`, aap-heavy, stall) | **12** | **0** |
| Legitimate multi-source fan-out with aap | 22 | — (query mix does not exercise this) |

Full artifact: `/tmp/replay/analyze_and_plan_audit.json`.

### Example old shapes the new docstring specifically targets

```
['emagine_sql_search', 'analyze_and_plan']                                # ritual after single SQL
['emagine_sql_search', 'analyze_and_plan', 'request_clarification']       # stacked stall
['emagine_graph_search', 'analyze_and_plan', 'emagine_graph_search',      # churn
 'emagine_sql_search']
```

None of these reproduced post-tightening on the same query mix.

## Known limitation — next follow-up

The 8 replays are all single-tool-happy-path turns where **skip** is
the correct answer, so the current data positively demonstrates the
*discourage* half of the docstring but not the *encourage* half.
Before declaring the primitive "right-sized", we still need a small
probe that exercises the three canonical trigger shapes:
cross-source conflict, partial-success branching, and last-round
allocation. Absence of evidence ≠ evidence of absence — the zero-call
rate on this mix is correct but incomplete.

## Files changed

- `src/retrieval_agent/tools/definitions/utility/think.py` — both
  docstrings rewritten; behaviour (logger call + return string +
  binding name) unchanged.
- `tests/unit/test_analyze_and_plan_description.py` — new, 5
  regression-guard tests.
