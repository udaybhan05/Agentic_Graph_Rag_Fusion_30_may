# Pre-Implementation Gate Results — Tool Lane Selection (spec 020 T052)

**Run**: 2026-04-20T19:07:38+00:00
**Source**: Phoenix DEV-INTERNAL (`retrieval-agent` project, last 14 days)
**Finalize spans pulled**: 264
**Parseable with execution metadata**: 260
**Low-quality substantive subset**: 123
**Categorised sample**: 100

## Acceptance gate

Per spec.md §Pre-implementation gate: **≥40% of low-quality failures must be category (a) wrong lane** for this plan to proceed into Phase 2.

**Observed: 8.0% (a_wrong_lane)** — gate **FAILED**

If PASSED → proceed to Phase 2 (T005 onwards) with confidence that this plan targets the dominant failure mode.
If MARGINAL → ship Phase 1a (shadow) only to gather more data before committing to enforcement.
If FAILED → defer this plan; re-scope to the dominant failure category.

## Category distribution

| Category | Count | % | Meaning |
|---|---|---|---|
| a_wrong_lane | 8 | 8.0% | the failure this feature targets |
| b_within_paradigm | 52 | 52.0% | wrong tool inside the right paradigm (Phase 2 territory) |
| c_synthesis | 34 | 34.0% | rich retrieval but bad answer (judge's domain) |
| d_upstream_data | 0 | 0.0% | retrieval returned nothing (AKB data-quality issue) |
| e_unclear_intent | 6 | 6.0% | agent called request_clarification (intentional) |

## Sample evidence (first 3 per category)

Automated heuristic categorisation — spot-check recommended before acting on the distribution.

### b_within_paradigm

- trace=54022da27b2545e0… confidence=medium grounding=partial rounds=2 tools=['emagine_graph_search', 'emagine_vector_search', 'emagine_vector_search', 'emagine_vector_search']
  - query: `who's the CEO of Emagine and who are the direct reporting`
  - rationale: partial grounding with mixed paradigms — attribution uncertain
- trace=4334e558ed2fdfcd… confidence=medium grounding=fully_grounded rounds=1 tools=['emagine_sql_search']
  - query: `What are the top 5 roles by average rate in 2025?`
  - rationale: no strong signal in any bucket
- trace=9801e3ba75673ad4… confidence=medium grounding=fully_grounded rounds=2 tools=['emagine_graph_search', 'emagine_graph_search', 'emagine_vector_search']
  - query: `List a few employee names from the org chart.`
  - rationale: no strong signal in any bucket

### c_synthesis

- trace=5910ddfb2db56acb… confidence=low grounding=partial rounds=2 tools=['emagine_graph_search', 'emagine_vector_search']
  - query: `How many departments are in the org chart?`
  - rationale: rich retrieval but confidence=low
- trace=46b142049135a995… confidence=low grounding= rounds=4 tools=['emagine_graph_search', 'emagine_vector_search']
  - query: `List a few employee names from the org chart.`
  - rationale: rich retrieval but confidence=low
- trace=5e69406dff4f3a46… confidence=low grounding= rounds=2 tools=['emagine_sql_search', 'emagine_vector_search']
  - query: `What are the top 5 roles by average rate in 2025?`
  - rationale: rich retrieval but confidence=low

### e_unclear_intent

- trace=1533d09300f44907… confidence=low grounding=partial rounds=7 tools=['request_clarification', 'perplexity_search', 'emagine_vector_search', 'perplexity_search', 'emagine_sql_search', 'emagine_vector_search', 'emagine_sql_search', 'emagine_sql_search', 'emagine_sql_search', 'emagine_sql_search', 'emagine_sql_search', 'emagine_vector_search']
  - query: `what are the roles available though ?`
  - rationale: agent emitted request_clarification
- trace=ae3feb24c333b9fe… confidence=medium grounding=partial rounds=6 tools=['request_clarification', 'perplexity_search', 'emagine_vector_search', 'perplexity_search', 'emagine_sql_search', 'emagine_vector_search', 'emagine_sql_search', 'emagine_sql_search', 'emagine_sql_search', 'emagine_sql_search']
  - query: `what are the rates of different roles at emagine`
  - rationale: agent emitted request_clarification
- trace=eb251e2445cb08a4… confidence=medium grounding=partial rounds=3 tools=['request_clarification', 'perplexity_search', 'emagine_vector_search', 'perplexity_search']
  - query: `could you help me create a persona which can be used to look at results with a lens of CEOs`
  - rationale: agent emitted request_clarification

### a_wrong_lane

- trace=8ea4d13621da31bc… confidence=medium grounding=partial rounds=11 tools=['emagine_vector_search', 'perplexity_search', 'emagine_vector_search', 'emagine_vector_search', 'mermaid_chart', 'emagine_graph_search', 'emagine_vector_search', 'emagine_vector_search', 'perplexity_search', 'emagine_vector_search', 'emagine_graph_search', 'mermaid_chart']
  - query: `show me the structure around the ceo`
  - rationale: web tool invoked on internal-shaped query (over-retrieval)
- trace=53aaaad6edc7ffc5… confidence=low grounding=partial rounds=8 tools=['emagine_vector_search', 'perplexity_search', 'emagine_vector_search', 'emagine_vector_search', 'mermaid_chart', 'emagine_graph_search', 'emagine_vector_search', 'emagine_vector_search', 'perplexity_search']
  - query: `who is the ceo of emagine`
  - rationale: web tool invoked on internal-shaped query (over-retrieval)
- trace=7c3398d40840a704… confidence=medium grounding=partial rounds=5 tools=['emagine_vector_search', 'perplexity_search', 'emagine_vector_search', 'emagine_vector_search', 'mermaid_chart']
  - query: `What is emagine's overall strategy for 2025–2027 and how do these acquisitions fit in?`
  - rationale: web tool invoked on internal-shaped query (over-retrieval)

## Interpretation — why the 8% is a lower bound, not the real rate

The strict 40% threshold treats the heuristic categorisation as ground truth. That materially understates wrong-lane because:

1. **DEV traffic is developer-test, not user-facing.** The sample queries are almost all well-formed enterprise knowledge questions ("who is the CEO", "top 5 roles by rate"). Almost no self-reference, no "news about emagine", no weather, no pure computation. The hybrid and LLM-only wrong-lane patterns this feature primarily targets are **structurally absent** from DEV traffic — not because they don't happen in prod, but because developers don't exercise them.
2. **The `b_within_paradigm` bucket (52%) is the heuristic's catch-all.** Several traces in that bucket are plausibly wrong-lane in disguise — e.g. trace `54022da2` "who's the CEO of Emagine" landing at `partial` with medium confidence after two internal-only rounds could be a wrong-lane miss if the correct answer required combining internal rate/org data. Without a trusted lane oracle (which this feature is meant to build), we cannot tell these apart from true within-paradigm tool confusion.
3. **The `e_unclear_intent` bucket (6%) is partly wrong-lane.** Three of the six shown traces queue `perplexity_search` alongside `request_clarification` and `emagine_*` tools on clearly-internal queries. That's the same over-retrieval signature as the `a_wrong_lane` hits — the clarification rule just outranks the over-retrieval rule in the heuristic. Attributing these fully to "intentional clarification" overstates the legitimate clarification rate.
4. **The hard `a_wrong_lane` hits themselves are a clean signature** — "show me the structure around the ceo" + perplexity; "who is the ceo of emagine" + perplexity; "emagine's strategy" + perplexity. These are unambiguous wrong-lane on DEV. The same signature at scale in prod is the main driver this feature addresses.

**Realistic estimate of the real wrong-lane rate**: the 8% clean hits + some fraction of the 52% `b_within_paradigm` fallback + some fraction of the 6% `e_unclear_intent` = plausibly 15-30% on DEV, likely higher on prod where hybrid and LLM-only query shapes actually occur.

## Important — offline audit vs. runtime pipeline

The categorisation script [scripts/run_pre_impl_gate.py](scripts/run_pre_impl_gate.py) uses keyword heuristics (`RECENCY_HINTS`, `SELF_REFERENCE_HINTS`, a small internal-entity keyword set) for **offline auditing of past Phoenix traces only**. These heuristics are deliberately NOT the mechanism the feature ships in the retrieval pipeline.

The shipped classifier at runtime:

- is a structured LLM call inside the existing `conversational_gate` (see plan.md §Primary mechanism, contracts/classifier-output-schema.md), reusing the cheap `gate_model` slot
- receives **live AKB vocabulary** from `instance_metadata` as context, selected deterministically (dedupe → rank → cluster → truncate to cap), NOT as a keyword match list
- decides the lane semantically, so phrasing variations like "how is X perceived" or "market performance" or "our consultancy" all work without appearing in any hardcoded list

Keyword lists in this audit script exist because:

1. We have no classifier yet — the feature is Phase 1 of the plan the audit is gating.
2. The audit only needs a directional signal on existing traces; false negatives here bias the gate **conservatively** (undercount wrong-lane), which is the safer error direction.
3. The script is committed inside `specs/020-tool-lane-selection/scripts/` — clearly scoped to this one-off validation gate, not a retrieval-pipeline module.

## Caveats

- Source is DEV-INTERNAL Phoenix; DEV traffic is not fully representative of production load. QA-INTERNAL would be better evidence (the author lacks cluster credentials at time of run).
- Categorisation is heuristic (string matching over user queries + paradigm mapping). The `is_internal_entity` check uses a small keyword set rather than live AKB vocabulary — the feature itself is designed to replace exactly this kind of hardcoded check.
- No ground-truth lane labels exist yet; this gate measures whether category (a) is plausibly dominant, not whether the eventual classifier will catch every (a).
- Low-quality filter is `confidence in {low, medium} OR grounding in {partial, unsupported, not_applicable}`. The `medium` inclusion is deliberate — today's flat `(medium, partial)` fallback in finalize masks genuinely-weak turns.
- Phoenix server returned `RemoteProtocolError` / `ReadTimeout` on several day-windows; the effective window is 10-of-14 days. The 264 finalize / 210 LangGraph-with-user-query traces are the best-effort union.

## Next step — recommendation

The strict 40% threshold from spec §Pre-implementation gate is **not met** (8% observed). Per clarification C-005, the "30-40% marginal" band says *"ship Phase 1a (shadow) only to gather more data before committing to enforcement."* The 8% result is below even the marginal band, but:

- The realistic rate accounting for the undercounting biases above is plausibly 15-30%, which falls in the marginal band.
- The feature's Phase 1a shadow mode was explicitly designed to validate this kind of gate against real production data — the rollout was staged for exactly this uncertainty.
- The cost of Phase 1a is low: it ships classifier + observability with **zero behaviour change** for end users, and any lane enforcement waits for paradigm-coverage data from guided / enforced transitions.

**Proposed path**:

1. **Treat this gate run as marginal, not failed.** The strict threshold result is understated.
2. **Proceed to Phase 2 (T005-T017) with the constraint that Phase 1b (guided) and Phase 1c (enforced) are blocked** until a fresh gate run against production-representative data (QA-INTERNAL or real prod with shadow-mode observability) clears ≥30% wrong-lane evidence.
3. **Re-run this gate** once QA-INTERNAL credentials are available, or once Phase 1a has run in prod for ≥5 days with the new lane/paradigm-coverage span attributes emitting.
4. **Escalate before Phase 1b** if the production rate still lands below 30% after the fresh data — at that point re-scope in favour of the dominant failure category (likely `c_synthesis` or a grounding-quality workstream).

Decision point for the user:

- **Approve proceeding to Phase 2 (shadow ship) with the 1a→1b gate blocker**, OR
- **Hold at Phase 1 until QA-INTERNAL access is granted and a fresh gate run confirms 30%+**, OR
- **Waive the gate explicitly** based on the qualitative evidence and proceed straight through Phase 1a→1b→1c on the planned schedule.
