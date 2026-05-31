# Phase 1 Data Model: Multi-Hop Graph Query Robustness

**Branch**: `feat/019-graph-query-debug-and-limits`
**Date**: 2026-04-20
**Plan**: [plan.md](plan.md)

All models are either new Pydantic classes or lightweight `NamedTuple`/`dataclass` extensions to types already living in `src/retrieval_agent/tools/definitions/graph/graph_search.py`. No cross-module imports are added.

---

## New or extended types

### `HopPattern` (new, internal `@dataclass(frozen=True)`)

A single parsed segment of a Cypher traversal, produced by the extended regex pack from R1.

| Field | Type | Source | Validation |
|---|---|---|---|
| `rel_type` | `str` | capture group from `_REL_PATTERN_RE` / `_REL_FULL_PATTERN_RE` | Must be non-empty. `rel_type in _SchemaIndex.rel_types` is checked later by the validator. |
| `direction` | `Literal["forward", "reverse", "undirected"]` | presence of `->` / `<-` tokens | Deterministic from the regex match. |
| `min_hops` | `int` | bounds parse (see R1) | `>= 1`. |
| `max_hops` | `int` | bounds parse (see R1) | `>= min_hops`. `max_hops > RA_GRAPH_MAX_HOP_DEPTH` triggers a hop-cap violation. |
| `is_variable_length` | `bool` | derived | True iff `min_hops != 1` or `max_hops != 1`. |

No state transitions — `HopPattern` is immutable.

---

### `Chain` (new, internal `@dataclass(frozen=True)`)

An ordered sequence of `HopPattern`s with known start and end labels. Derived by BFS over `_SchemaIndex.rel_endpoints` up to `RA_GRAPH_MAX_HOP_DEPTH` (see R3).

| Field | Type | Validation |
|---|---|---|
| `start_label` | `str` | Must be in `_SchemaIndex.labels`. |
| `end_label` | `str` | Must be in `_SchemaIndex.labels`. |
| `hops` | `tuple[HopPattern, ...]` | Length `>= 1`, `<= RA_GRAPH_MAX_HOP_DEPTH`. Every hop's `rel_type` must be in `_SchemaIndex.rel_types`. |
| `total_min_hops` | `int` | Sum of `min_hops` across `hops`. |
| `total_max_hops` | `int` | Sum of `max_hops` across `hops`. |

Chain enumeration is deterministic and pure: same `_SchemaIndex` in → same `chains` out.

---

### `_SchemaIndex` (extended, existing `NamedTuple`)

Adds one derived field. Existing fields untouched for backwards compatibility with the validator shipped in commit `1f4dcd9`.

| Existing field | Unchanged |
|---|---|
| `labels: frozenset[str]` | — |
| `rel_types: frozenset[str]` | — |
| `properties_per_label: dict[str, frozenset[str]]` | — |
| `all_properties: frozenset[str]` | — |
| `rel_endpoints: frozenset[tuple[str, str, str]]` | — |

| New field | Type | Semantics |
|---|---|---|
| `chains` | `tuple[Chain, ...]` | Cached BFS enumeration up to `RA_GRAPH_MAX_HOP_DEPTH`, sorted by `(total_min_hops, start_label, end_label)` for deterministic rendering. |

Implementation note: because `NamedTuple` requires all fields to be known at declaration, we promote `_SchemaIndex` to a small frozen `@dataclass`. Migration is local — the only `_SchemaIndex(...)` call site is inside `_build_schema_index`.

---

### `CypherExecutionEnvelope` (extended)

The tool output dict assembled at the end of `create_graph_search_tool`. Existing keys preserved; new keys added with sensible defaults so downstream consumers that don't know about them continue to work.

| Existing keys | Unchanged |
|---|---|
| `rows`, `metadata`, `references_used`, `cypher_executed`, `candidates_tried`, `repair_hint` | — |

| New keys | Type | Default | Populated by |
|---|---|---|---|
| `hop_count_max` | `int` | `1` | Max of `total_max_hops` across executed Cypher's parsed chains. |
| `used_variable_length` | `bool` | `False` | True iff any executed segment had `is_variable_length=True`. |
| `truncated` | `bool` | `False` | See truncation rule in R4. |
| `truncation_reason` | `str \| None` | `None` | `"row_limit"` or `"akb_warning"` when `truncated` is True. |

Invariants:

- `truncated == False` ⇒ `truncation_reason is None`.
- `truncated == True` ⇒ `truncation_reason in {"row_limit", "akb_warning"}`.
- `hop_count_max >= 1` always (single-hop queries set it to `1`).

---

### `RenderedSchema` (conceptual — not a class)

The string produced by `_build_schema_context`. Shape extended from today's:

```
Labels:
- Label1 | name=prop1 | id=prop2
- Label2 | ...
Relationship Types:
- REL1 (from Label1 to Label2)
- REL2 ...
```

…to:

```
Labels:
- ... (unchanged)
Relationship Types:
- ... (unchanged)
Connectable Chains (depth <= 5):
- (Label1)-[:REL1]->(Label2)-[:REL2]->(Label3)
- (Label1)-[:REL1]->(Label4)
- ...
```

Degradation rule (budget-aware): if the total rendered text exceeds `_DEFAULT_SCHEMA_TEXT_BUDGET`, drop chains by descending length first (longest chains dropped first), then if still over budget emit `[truncated: N chains omitted]` and log once. Flat labels / relationship types are never dropped — chain-aware rendering is strictly additive.

---

## Validation rules (summary, not exhaustive)

Rules added by this feature on top of the validator shipped in commit `1f4dcd9`:

| Rule | Where enforced | Source requirement |
|---|---|---|
| Every parsed hop's `rel_type` must be in `_SchemaIndex.rel_types`. | `_validate_cypher_against_schema` | FR-004, FR-005 |
| Variable-length syntax with a known `rel_type` is always accepted, regardless of bounds. | `_validate_cypher_against_schema` | FR-004 |
| `total_max_hops > RA_GRAPH_MAX_HOP_DEPTH` triggers a precise `hop_depth_exceeded` violation, naming the actual depth and the cap. | `_validate_cypher_against_schema` | FR-008 |
| When a query's start and end labels are resolvable, the chain they form must match at least one chain in `_SchemaIndex.chains` (or be rejected with a "chain not connectable in schema" message). Untyped endpoints stay conservative — no false positive. | `_validate_cypher_against_schema` | FR-006, FR-007 |
| Row-truncation envelope fields must be populated on every tool return (success or empty). | `create_graph_search_tool` | FR-009, FR-011 |
| Single-hop code path (no variable-length segments, `hop_count_max == 1`) must produce identical output shape as pre-feature. Guarded by a dedicated regression test. | `tests/unit/test_graph_search.py` | FR-010 |

---

## Observability

Every new field above is surfaced on the existing `graph_search_complete` structured log event:

- `hop_count_max`, `used_variable_length`, `truncated`, `truncation_reason` — from the envelope, always.
- `declared_chains: list[str]` — a projection of `CypherPlan.references_used` + the generated Cypher's parsed chains, joined as `"Label-[:REL]->Label"` strings; aids correlation between planner intent and executed Cypher.
- `planner_chain_render_budget_hit: bool` — logged once per turn if the rendered schema block hit the budget and dropped chains.

No new log levels, no new logger names. All fields flow through the existing structlog pipeline and are consumed by the existing Phoenix / finalize observability stack.
