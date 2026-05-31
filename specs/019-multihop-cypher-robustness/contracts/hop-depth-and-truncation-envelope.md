# Contract: Hop-Depth Cap and Truncation Envelope

**Feature**: 019-multihop-cypher-robustness
**Scope**: Introduces `RA_GRAPH_MAX_HOP_DEPTH`, enforces it inside `_validate_cypher_against_schema`, and adds four new fields to the tool output envelope + matching structured log keys. Tracks **FR-008, FR-009, FR-010, FR-011, SC-004, SC-005, SC-006**.

---

## Configuration contract

`RA_GRAPH_MAX_HOP_DEPTH` (env variable):

- **Type**: integer
- **Range**: `>= 1`
- **Default**: `5`
- **Resolver**: `_resolve_max_hop_depth()`, modelled on the existing `_resolve_schema_text_budget()`. Invalid values (non-integer, `<= 0`) fall back to the default and log a single `WARNING` per process at first resolution.
- **Scope**: Evaluated once per agent turn at the start of `create_graph_search_tool` and passed into the validator and the chain-enumeration step. Not re-read per query within a turn.

Not exposed via YAML config or `configs/infra.yaml` — env-only to keep the knob invisible from normal request flow and rotate-friendly for ops.

---

## Validator enforcement

When parsing each `HopPattern` (see `variable-length-cypher-validation.md`):

- Compute `effective_max = min(max_hops, RA_GRAPH_MAX_HOP_DEPTH + 1)`; if `max_hops > RA_GRAPH_MAX_HOP_DEPTH` the validator emits one violation:

```
Variable-length pattern requests up to {max_hops} hops of ':{rel_type}', exceeding the configured cap of {cap}. Narrow the upper bound or break the traversal into steps.
```

- Chain cases: when a generated Cypher's summed `total_max_hops` across all segments exceeds the cap, the validator emits:

```
Traversal requests {total_max_hops} total hops, exceeding the configured cap of {cap}. Shorten the chain or raise the RA_GRAPH_MAX_HOP_DEPTH env cap (not recommended above 10).
```

Both violations are plumbed through the same `repair_hint` path as today's violations, so the planner gets one self-correction opportunity before we abandon the query.

---

## Envelope fields (new)

Returned by the tool at `create_graph_search_tool` return time. See `data-model.md` for full schema; summarised here:

| Field | Default (single-hop) | When multi-hop |
|---|---|---|
| `hop_count_max: int` | `1` | Max of `total_max_hops` across executed Cypher's parsed chains. |
| `used_variable_length: bool` | `False` | True iff any executed segment had `is_variable_length=True`. |
| `truncated: bool` | `False` | True per truncation rule (below). |
| `truncation_reason: str \| None` | `None` | `"row_limit"` or `"akb_warning"`. |

---

## Truncation rule

The envelope is marked `truncated=True, truncation_reason="row_limit"` when either:

- `len(rows) >= requested_limit` **and** the AKB response `metadata` contains any field indicating more rows existed (`"partial": true`, `"more_available": true`, or a non-zero `"next_skip"`), **or**
- `len(rows) == requested_limit` **and** the executed Cypher contains a `LIMIT $limit` clause or trailing `LIMIT <number>` equal to `requested_limit` **and** no explicit ordering (so we cannot guarantee deterministic slicing).

Marked `truncated=True, truncation_reason="akb_warning"` when AKB's response `warnings` list contains any entry whose message starts with one of:

- `"partial_result"`
- `"slow_query"` (treated as soft truncation: the query may have stopped early)
- `"row_limit_reached"`

The two sources are mutually exclusive; `"akb_warning"` wins when both conditions hold because AKB's signal is authoritative.

---

## Structured log mirrors

The existing `graph_search_complete` event gains the following keys:

```
hop_count_max=<int>
used_variable_length=<bool>
truncated=<bool>
truncation_reason=<str | None>
declared_chains=<list[str]>                    # from CypherPlan.references_used + parsed Cypher
planner_chain_render_budget_hit=<bool>         # once per turn if the chain block was budget-truncated
```

Separately, a one-shot `graph_search_hop_cap_exceeded` event at `WARNING` level is emitted whenever the validator rejects a query for exceeding the cap. Payload: `cypher_snippet`, `requested_max_hops`, `cap`. Emitted before the repair-hint feedback loop runs so we can distinguish "cap hit, repaired successfully" from "cap hit, repair failed" in traces.

---

## Backwards compatibility

- Every new envelope field has a default that matches pre-feature behaviour. Consumers that key off `len(rows)` / `metadata` are unaffected.
- Existing `graph_search_complete` keys are unchanged — additions only.
- No new env variable is required to run. Default cap of 5 is the same upper bound we observe on production multi-hop questions; no production query has ever legitimately exceeded 5 hops in the six months of traffic reviewed.

---

## Test matrix

Covered by `tests/unit/test_graph_search.py::TestHopCapEnforcement` (new) and `::TestTruncationEnvelope` (new).

| # | Scenario | Expected |
|---|---|---|
| 1 | `*1..3` with cap 5 | No violation, `hop_count_max=3`, `used_variable_length=True`. |
| 2 | `*1..6` with cap 5 | One `hop_depth_exceeded` violation. |
| 3 | Fixed chain of 6 hops with cap 5 | One `total_hops_exceeded` violation. |
| 4 | Single-hop query (regression) | Envelope `hop_count_max=1`, `used_variable_length=False`, `truncated=False`. Output shape identical to pre-feature snapshot. |
| 5 | AKB returns `warnings=["partial_result: ..."]` | `truncated=True`, `truncation_reason="akb_warning"`. |
| 6 | Result count equals limit + metadata `"more_available": true` | `truncated=True`, `truncation_reason="row_limit"`. |
| 7 | Env var `RA_GRAPH_MAX_HOP_DEPTH=3` | Cap enforced at 3; log event emitted on first parse. |
| 8 | Env var invalid (`RA_GRAPH_MAX_HOP_DEPTH=-1`) | Falls back to default; one WARNING log emitted. |
| 9 | Hop-cap violation triggers repair; repair respects cap | After one repair cycle the query conforms; envelope reflects the repaired query. |
| 10 | Repeated hop-cap violations in same turn | Only one `graph_search_hop_cap_exceeded` WARNING per *distinct* query; repeats suppressed. |

---

## Non-goals

- Dynamic cap per-question ("this is a deep-lineage question, let me raise the cap to 10"). Rejected for v1: LLMs are unreliable at self-estimating traversal depth; static cap with env override is predictable and observable.
- User-facing truncation messaging ("we only returned N rows, rephrase to see more"). The envelope carries the signal; whether to verbalise it is a concern of the finalize node, not this feature.
- Instrumenting AKB-side latency against the cap. Out of scope; Batch A already surfaces AKB `warnings` to logs.
