# Contract: Variable-Length Cypher Validation

**Feature**: 019-multihop-cypher-robustness
**Scope**: Extends `_validate_cypher_against_schema` and the regex pack in `src/retrieval_agent/tools/definitions/graph/graph_search.py` to correctly accept and reject variable-length relationship patterns. Tracks **FR-004, FR-005, SC-003**.

---

## Syntactic forms accepted

The validator MUST accept these read-only patterns without raising a violation, provided the relationship type is declared in `_SchemaIndex.rel_types`:

| Form | Example | `HopPattern` bounds |
|---|---|---|
| Fixed single hop | `-[:REL]->` | `(1, 1)` |
| Fixed single hop with alias | `-[r:REL]->` | `(1, 1)` |
| Unbounded variable | `-[:REL*]->` | `(1, RA_GRAPH_MAX_HOP_DEPTH)` |
| Exact length | `-[:REL*3]->` | `(3, 3)` |
| Bounded range | `-[:REL*1..4]->` | `(1, 4)` |
| Upper bound only | `-[:REL*..3]->` | `(1, 3)` |
| Lower bound only | `-[:REL*2..]->` | `(2, RA_GRAPH_MAX_HOP_DEPTH)` |
| Undirected variant | `-[:REL*1..3]-` | bounds as above, `direction="undirected"` |
| Reverse variant | `<-[:REL*1..3]-` | bounds as above, `direction="reverse"` |

---

## Violations produced

| Condition | Violation message template |
|---|---|
| Relationship type in any variable-length pattern is not in `_SchemaIndex.rel_types` | `"Unknown relationship type '{rel_type}' (variable-length pattern '{pattern_snippet}'). Available types include: {top_5}."` |
| `max_hops > RA_GRAPH_MAX_HOP_DEPTH` | `"Variable-length pattern requests up to {max_hops} hops of ':{rel_type}', exceeding the configured cap of {cap}. Narrow the upper bound or break the traversal into steps."` |
| `min_hops > max_hops` (malformed bounds) | `"Variable-length bounds '{min}..{max}' for ':{rel_type}' are inverted. Fix the pattern."` |
| Variable-length segment without a relationship type (e.g. `-[*1..3]-`) | `"Variable-length pattern '{snippet}' has no relationship type. Add a typed relationship (e.g. ':REL') to keep traversals bounded."` |

Exactly one violation MUST be produced per distinct offending pattern. Duplicates in the same query MUST be deduplicated (same existing behaviour as label / relationship / property violations).

---

## Invariants

1. **No false positive on valid variable-length syntax**. For any test fixture in `tests/unit/fixtures/multihop_cypher/valid_patterns.json`, `_validate_cypher_against_schema(cypher, index) == []`.
2. **100 % true-positive on curated invalid patterns**. For any fixture in `invalid_patterns.json`, at least one violation is returned and its message names the broken element.
3. **Backwards-compatible on single-hop Cypher**. For any Cypher string that contains no `*` inside a relationship pattern, the violation list MUST equal the list produced by the pre-feature validator (byte-for-byte).
4. **String literals still stripped first**. `_strip_string_literals` runs before the extended regex so `RETURN 'R*1..3'` remains inert.
5. **Deterministic across runs**. Same `(cypher, index)` input ⇒ same ordered list of violations.

---

## Test matrix

Covered by `tests/unit/test_graph_search.py::TestVariableLengthValidation` (new) and `::TestMultiHopCorpus` (new, parameterised over the JSON fixtures).

| # | Category | Example Cypher | Expected |
|---|---|---|---|
| 1 | Valid fixed | `MATCH (p:Person)-[:WORKS_AT]->(c:Company) RETURN p` | `[]` |
| 2 | Valid unbounded | `MATCH (p:Person)-[:REPORTS_TO*]->(m:Person) RETURN m` | `[]` |
| 3 | Valid bounded | `MATCH (p:Person)-[:REPORTS_TO*1..3]->(m:Person) RETURN m` | `[]` |
| 4 | Valid upper only | `MATCH (p:Person)-[:REPORTS_TO*..2]->(m:Person) RETURN m` | `[]` |
| 5 | Valid lower only | `MATCH (p:Person)-[:REPORTS_TO*2..]->(m:Person) RETURN m` | `[]` |
| 6 | Valid reverse | `MATCH (p:Person)<-[:REPORTS_TO*1..3]-(m:Person) RETURN m` | `[]` |
| 7 | Invalid rel type in var-length | `MATCH (p:Person)-[:FNORD*]->(m:Person) RETURN m` | 1 violation naming `FNORD` |
| 8 | Depth overrun | `MATCH (p:Person)-[:REPORTS_TO*1..99]->(m) RETURN m` with cap = 5 | 1 `hop_depth_exceeded` violation naming `99` and `5` |
| 9 | Inverted bounds | `MATCH (p:Person)-[:REPORTS_TO*5..2]->(m) RETURN m` | 1 `inverted_bounds` violation |
| 10 | Untyped var-length | `MATCH (p:Person)-[*1..3]->(m) RETURN m` | 1 `missing_rel_type` violation |

---

## Non-goals (explicit)

- Supporting variable-length with multiple alternative types (`-[:A|B*1..3]->`). These are valid Cypher but the planner does not emit them today; if production traffic starts using them we extend in a follow-up.
- Supporting named-path captures (`p = (a)-[:R*]-(b)`). Out of scope; the validator treats them as opaque today and this feature preserves that.
- Validating that the underlying graph instance actually has data for a chain. That's a runtime concern handled by the empty-result repair path already in place.
