# Contract: Entity-Chain Schema Rendering

**Feature**: 019-multihop-cypher-robustness
**Scope**: Extends `_build_schema_context` and `_build_schema_index` in `src/retrieval_agent/tools/definitions/graph/graph_search.py` to surface connectable entity chains to the planner. Tracks **FR-006, SC-001, SC-002**.

---

## Chain enumeration algorithm

Given `_SchemaIndex.rel_endpoints` — a set of `(from_label, rel_type, to_label)` triples — enumerate every chain of length `1..d` where `d = RA_GRAPH_MAX_HOP_DEPTH`. Algorithm is a standard BFS with cycle prevention:

1. Seed a frontier with one chain per triple: `[Chain(start=from, end=to, hops=[(rel_type, forward, 1, 1)])]`.
2. While the frontier is non-empty and current depth `< d`:
   - For each chain `C` in the frontier, for each triple `(from, rel_type, to)` where `from == C.end_label`:
     - If extending would create a simple cycle back to `C.start_label` *with a different rel_type at least once* — keep it (Person → Manages → Person is valid).
     - If extending would repeat the exact same `(from, rel_type, to)` triple adjacent to itself — skip (catches degenerate `A-R-A-R-A` loops; variable-length is the intended idiom for these).
     - Otherwise, create `C' = C + hop`, push to next frontier.
3. Concatenate all frontiers. Sort by `(total_min_hops, start_label, end_label, rel_type_sequence)` for deterministic output.

Complexity: `O(|rel_endpoints|^d)` worst case; on the live AKB schema (~60 endpoints, d=5) empirically ≤ 500 chains and ≤ 10 ms wall time.

Cache: `_SchemaIndex.chains` is computed once inside `_build_schema_index` and memoised there. Invalidation is automatic because `_SchemaIndex` is rebuilt once per agent turn.

---

## Rendered output format

The string produced by `_build_schema_context` gains one new section, appended after the existing `Relationship Types:` block:

```
Connectable Chains (depth <= {RA_GRAPH_MAX_HOP_DEPTH}):
- ({start_label})-[:{rel_1}]->({mid_1})-[:{rel_2}]->({end_label})
- ({start_label})-[:{rel_1}]->({end_label})
- ...
```

Rendering rules:

1. Directions are encoded in the arrows: `->` for forward, `<-` for reverse (reverse is only used when the schema declares the rel endpoint in the reverse direction).
2. Variable-length hops are NOT rendered here (chains are over fixed single hops). The planner knows it may wrap any hop in `*1..N` syntax; the chain list is the canonical backbone.
3. Self-joins (`Person → Manages → Person`) ARE rendered.
4. Chains are sorted deterministically so prompt caching stays effective.
5. If the rendered schema text would exceed `_DEFAULT_SCHEMA_TEXT_BUDGET`, chains are dropped in reverse sort order (longest / least-common first) until it fits, followed by an explicit trailing marker: `[truncated: N chains omitted]`. Flat labels and relationship types are never dropped.

---

## Planner prompt wiring

`_PLANNER_BASE_RULES` gains one additional rule line (inserted before "Schema:"):

> "When a question spans multiple entities, pick a chain from the `Connectable Chains` block and express the traversal in a single Cypher query. Use variable-length syntax (`*1..N`) for repeated same-type hops. Never emit a chain that is not in that block."

`_build_planner_system_prompt` composes the rules, the rendered schema (now including chains), and the few-shot examples in the same order as today — no structural refactor.

`_build_few_shot_examples` gains one additional example when at least one multi-hop chain exists in `_SchemaIndex.chains`. The example is synthesised by picking the shortest chain that starts and ends at labels with a `name`-like property and emitting:

```cypher
MATCH ({start_var}:{start_label})
WHERE toLower({start_var}.{name_prop}) CONTAINS toLower($term)
MATCH ({start_var})-[:{rel_1}]->...->({end_var}:{end_label})
RETURN {end_var} LIMIT $limit
```

Generation is deterministic on `(schema_index, term)` inputs.

---

## Invariants

1. **No orphan labels or rel_types in chains**. Every element of every chain MUST already appear in the `Labels:` or `Relationship Types:` blocks of the same rendered schema.
2. **Deterministic output**. Same `_SchemaIndex` in ⇒ byte-identical `Connectable Chains` block out.
3. **Budget-safe**. `len(rendered_schema) <= _DEFAULT_SCHEMA_TEXT_BUDGET` is preserved for all schema fixtures in the test suite. A dedicated test asserts this for a synthesised 80-label × 120-endpoint worst-case index.
4. **Zero impact on single-hop prompts**. When `_SchemaIndex.chains` is empty (single-label schemas), the `Connectable Chains` section is omitted entirely.
5. **Planner references validate against chains**. Any `SchemaReference` chain declared in `CypherPlan.references_used` MUST match at least one rendered chain, or the validator rejects the plan with a `chain_not_in_schema` violation.

---

## Test matrix

Covered by `tests/unit/test_graph_search.py::TestChainEnumeration` (new) and `::TestSchemaContextFormatting` (extended).

| # | Scenario | Expected |
|---|---|---|
| 1 | Two-label schema with one relationship | One chain of length 1; `Connectable Chains` section present. |
| 2 | Triangular schema (A→B→C, A→C) | Three chains (A→B, B→C, A→B→C) in deterministic order. |
| 3 | Cycle (A→B→A via different rel_type) | Chain includes the cycle; no infinite enumeration. |
| 4 | Oversized schema (80 labels, 120 endpoints, depth 5) | Enumeration terminates < 50 ms; rendered text respects budget with `[truncated: N chains omitted]` marker. |
| 5 | Empty schema | `chains == ()`; `Connectable Chains` section omitted entirely. |
| 6 | Multi-hop plan references an invalid chain | Validator emits exactly one `chain_not_in_schema` violation naming the offending path. |

---

## Non-goals

- Chain *ranking* by question relevance. Today the chain block is a flat list; an NLP-driven re-rank could come later. Rejected as premature (see research R3).
- Chain enumeration across multiple graphs (e.g. tenant A + tenant B). Each agent turn is single-tenant; not applicable.
- Cross-schema chain export (e.g. exposing `chains` to other tools). Purely local to the graph-search planner.
