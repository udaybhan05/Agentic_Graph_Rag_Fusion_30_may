# Feature Specification: Multi-Hop Graph Query Robustness

**Feature Branch**: `019-multihop-cypher-robustness`
**Created**: 2026-04-20
**Status**: Draft
**Input**: User description: "Make multi-hop graph questions more robust and efficient without fail. Also add validator support for variable-length relationships (Batch B #6) and chain-aware schema rendering (Batch B #7)."

## User Scenarios & Testing *(mandatory)*

### User Story 1 — Reliable answers for relationship-traversal questions (Priority: P1)

A business user (tech lead, account manager, or analyst) asks the retrieval agent a question whose answer requires traversing two or more hops in the knowledge graph — e.g. "How would business be affected when Lars Bloch has left the company?", "Which projects are at risk if a key consultant leaves account X?", "Who are the technical leads on every engagement sponsored by this client?". Today, such questions frequently return "no data found" even when the underlying graph contains the answer, because the graph tool generates single-hop queries or queries that the validator rejects without a useful repair path. The user expects the agent to either return the correct answer or an explicit, honest "I couldn't determine this from the graph" — never silent fabrication or silent emptiness.

**Why this priority**: This is a production regression surfaced by the tech lead against the live service. Multi-entity questions are a primary use-case for the graph tool; they are precisely the questions a fulltext keyword search cannot answer, so failures here erode trust in the whole graph capability and push users back to less accurate surfaces.

**Independent Test**: Pick 10 representative multi-hop questions from production traffic (or construct them against the known schema: person → role → client → engagement, person → skill → project, etc.). Run each through the agent. At least 9/10 return a grounded answer or an explicit, correctly-attributed "no matching path found" — none return a fabricated or hallucinated answer, and none fail because of avoidable validator false positives.

**Acceptance Scenarios**:

1. **Given** a question that requires traversing at least two distinct relationship types, **When** the user submits it, **Then** the agent generates a query pattern that spans all the required hops on the first attempt (no wasted empty-result repair cycles for this reason).
2. **Given** a question whose answer would require a chain of up to five hops of the same relationship type, **When** the user submits it, **Then** the agent expresses that traversal using a variable-length pattern (not unrolled hops) and executes it successfully.
3. **Given** a question whose answer legitimately does not exist in the graph, **When** the user submits it, **Then** the response is an explicit, correctly-labelled "no matching path found" with sufficient detail for the asker to reformulate — not a fabricated story.

---

### User Story 2 — Validator does not reject legitimate multi-hop queries (Priority: P1)

An agent run generates a Cypher query that uses variable-length relationship patterns, optional hops, or intermediate-node wildcards to answer a multi-entity question. Today, the internal schema validator treats these patterns as malformed because it only understands single-fixed-hop patterns; it reports false-positive "unknown relationship type" or "missing endpoint" errors and forces an unnecessary repair loop that often degrades the query. The user expects the validator to correctly recognise the full range of read-only traversal patterns supported by the underlying graph.

**Why this priority**: Without this, Story 1 cannot land reliably — every multi-hop fix made in the planner would be undone by the validator. This is a direct dependency of P1 and shares the same priority.

**Independent Test**: Take a fixed set of representative Cypher queries that exercise (a) simple single-hop, (b) variable-length relationships with and without bounds, (c) chained fixed-hop patterns, (d) optional patterns, and (e) intentionally invalid patterns referencing unknown labels or relationship types. Feed each to the validator. All valid queries must pass; all invalid queries must be flagged with a precise reason; no legitimate pattern may be flagged.

**Acceptance Scenarios**:

1. **Given** a query with a variable-length pattern whose relationship type exists in the schema, **When** the validator runs, **Then** it reports no schema violations.
2. **Given** a chained multi-hop pattern where every label and relationship type exists in the schema, **When** the validator runs, **Then** it reports no schema violations.
3. **Given** a variable-length pattern that references a relationship type absent from the schema, **When** the validator runs, **Then** it reports that relationship as unknown with the exact type name.

---

### User Story 3 — Agent understands which entity chains the graph actually supports (Priority: P2)

When the agent plans a multi-hop query, its understanding of the graph today is a list of node labels plus a list of relationship types in isolation. It has to guess which chains are connectable (e.g. "can I go Person → Company → Project in one query?"). This guessing leads to queries that either traverse non-existent combinations or miss legitimate ones. The user expects the agent to receive, at planning time, an explicit view of which chains the schema supports — so it can compose multi-hop traversals confidently, without repair loops.

**Why this priority**: This is the preventive fix for Stories 1 and 2 — it reduces the rate of bad multi-hop queries at generation time instead of catching them downstream. It is lower priority than the two above because even without it the planner can still succeed (just less often on the first try), but with it the whole surface becomes more efficient (fewer LLM calls, lower cost, lower latency).

**Independent Test**: On an offline prompt-evaluation harness, compare first-attempt Cypher quality on the same set of multi-hop questions before and after this change. Measure (a) the rate of queries that reference a non-existent chain, and (b) the rate of queries that use fewer hops than the question requires. Both rates must decrease meaningfully without any regression on single-hop questions.

**Acceptance Scenarios**:

1. **Given** a knowledge graph with N connectable entity chains, **When** the agent plans a query, **Then** its view of the schema includes those chains in a form it can quote back when justifying its query.
2. **Given** a question whose answer requires a chain that does exist in the schema, **When** the agent plans, **Then** the generated query references that chain (verifiable via the self-declared references on the plan).
3. **Given** a question whose answer would require a chain that does not exist in the schema, **When** the agent plans, **Then** the agent either rejects the question with an explicit "graph does not support this traversal" response, or chooses an alternative tool, rather than emitting a query that will fail.

---

### Edge Cases

- **Very deep chains**: How does the system handle questions that would require 6+ hops? The expectation is graceful degradation with an upper hop bound; beyond that, the agent explains the bound rather than crashing or timing out.
- **Cycles**: How does the system handle traversals where the same entity class appears on both ends (e.g. Person → Manages → Person)? The expectation is that self-joining patterns are supported and terminated correctly, not infinite-looped.
- **Missing endpoint data**: How does the system handle the case where the schema declares a chain exists but the graph instance has no rows for it? The expectation is an explicit "no matching path found" with the specific hop that produced zero rows — not silent emptiness.
- **Large result volumes**: How does the system handle multi-hop queries whose result set would exceed the server's maximum row limit? The expectation is that the query applies a deterministic ordering and an explicit cap, and the response declares "results truncated at N" rather than returning the first N silently.
- **Mixed-direction traversal**: How does the system handle questions that require traversing some relationships forward and others backward (e.g. "who worked on projects sponsored by X's parent account")? The expectation is first-class support for either direction where the schema permits it.
- **Questions the graph cannot answer alone**: How does the system handle multi-hop questions that need augmentation from documents or web search? The expectation is unchanged from today: fall back to other tools; this feature does not regress that path.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: The graph query planning stage MUST recognise when a user question requires more than one hop and MUST produce a query pattern that spans all the required hops in a single call on the first attempt, without relying on downstream repair loops.
- **FR-002**: The graph query planning stage MUST support expressing repeated traversals of the same relationship type as a bounded variable-length pattern, not by unrolling into multiple copies of the same hop.
- **FR-003**: The planning stage MUST declare, as part of the plan, the specific entity-chain references it used, and the system MUST validate those references against the live schema before executing the query.
- **FR-004**: The schema validator MUST correctly accept read-only Cypher patterns that include (a) variable-length relationship patterns with and without upper/lower bounds, (b) chained fixed-hop patterns traversing multiple relationship types, (c) optional patterns, and (d) patterns in either direction.
- **FR-005**: The schema validator MUST reject any query that references a node label, a relationship type, or a relationship chain that the live schema does not support, and MUST identify the specific unsupported element in a single concise message the planner can use to self-repair.
- **FR-006**: The view of the schema surfaced to the planner MUST include not just the flat list of labels and relationship types but also which start/end label combinations are connectable, so the planner can compose multi-hop traversals without guessing.
- **FR-007**: When a generated query traverses a chain that the schema does not support, the system MUST surface that as a precise violation (naming the unsupported hop) and either steer the planner to a valid alternative or, if none exists, return an honest "no matching path found" rather than fabricating an answer.
- **FR-008**: Each read-only graph query MUST apply an explicit upper bound on hop depth to prevent runaway traversals, and the bound MUST be configurable without a code change.
- **FR-009**: When a multi-hop query's result set would exceed the configured row cap, the response MUST declare that results were truncated and at what depth/size, so the downstream agent can decide whether to rephrase rather than assuming completeness.
- **FR-010**: The system MUST continue to succeed on single-hop questions at or above current quality — this feature MUST NOT regress single-hop behaviour.
- **FR-011**: Observability MUST expose, for every graph query attempt: the declared entity-chain references, the hop count, whether variable-length patterns were used, the row count, and any truncation or warning emitted by the underlying graph service. These MUST be available in existing structured logs and traces, not gated behind a separate debug flag.

### Key Entities

- **Entity Chain**: An ordered sequence of node labels connected by relationship types and directions (e.g. "Person — WORKS_AT → Company — HAS_PROJECT → Project"). Has attributes: start label, end label, ordered list of hops, and a total length. The set of chains supported by the schema is derivable from the list of labels and the list of relationship endpoints.
- **Relationship Pattern**: A single segment of a query traversal, characterised by a relationship type, a direction, and an optional length range (e.g. exactly 1, 1–3, unbounded up to cap). May or may not be variable-length.
- **Plan Reference**: A self-declaration made by the planner alongside each generated query, naming the labels, relationship types, and chains the query relies on. Used by the validator to cheaply pre-check the query against the schema before executing it.
- **Schema View**: The representation of the graph schema delivered to the planner. Today contains labels and properties; this feature adds connectable chains as a first-class element of that view.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: On a fixed benchmark of multi-hop questions drawn from production traffic, the proportion of runs that return a grounded answer (rather than empty, hallucinated, or failed) rises by at least 30 percentage points compared to the baseline measured immediately before this feature ships.
- **SC-002**: On the same benchmark, the proportion of runs that reach the empty-result repair path drops by at least 50 percent, because more queries succeed on the first attempt.
- **SC-003**: The validator flags zero false positives on a curated corpus of at least 30 legitimate read-only multi-hop and variable-length query patterns, and flags 100 percent of a curated corpus of at least 30 intentionally-invalid queries with a specific, human-readable reason.
- **SC-004**: On single-hop questions, the grounded-answer rate does not drop by more than 1 percentage point compared to the pre-feature baseline (no regression).
- **SC-005**: Median latency for multi-hop questions decreases by at least 20 percent, primarily due to fewer repair-loop iterations and fewer wasted tool calls.
- **SC-006**: In end-to-end traces, for every multi-hop query attempt, the declared entity-chain references, hop count, variable-length usage, row count, and any truncation/warning are all visible without enabling additional debug flags.

## Assumptions

- The underlying graph service exposes a read-only query interface that already accepts variable-length and chained patterns, and already provides the label/relationship/endpoint metadata needed to derive the set of connectable chains. This feature adds no new dependency on the graph service beyond what it already offers.
- "Multi-hop" in this feature means up to a configurable maximum (e.g. 5 hops) for variable-length patterns. Questions that would legitimately require deeper traversals are rare in production traffic and out of scope for this iteration.
- The graph schema is stable enough within a single agent run that the planner's schema view can be captured once per run without needing live invalidation mid-turn.
- The agent continues to treat the graph as one of several retrieval surfaces; when the graph cannot answer a multi-hop question (because the chain does not exist, or the data is not present), the existing orchestration falls back to other tools. This feature does not change that fallback policy.
- Observability fields added by this feature flow into the same structured-log/trace pipeline already used by the agent — no new observability infrastructure is introduced.
- The benchmark corpora referenced in Success Criteria (multi-hop questions, valid and invalid query patterns) will be curated as part of the implementation work; they do not exist today.
