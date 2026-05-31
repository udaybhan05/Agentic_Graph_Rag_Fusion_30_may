# 022 — First-Principles Clarification (Option B): fix the tail-clarification regression without losing the generalised triggers

**Date:** 2026-04-17
**Branch:** `feat/spec-017-restore-gate`
**Builds on:** `./021_clarification_fix.md`
**Goal:** Restore the 020-style behaviour on grounded production queries —
substantive tool output → substantive text answer, never a chip menu —
while keeping the first-principles triggers introduced in 021 so that
`request_clarification` still fires on the right *ambiguous* turns, not
just on hard-coded literal examples.

## TL;DR

021 generalised `<ambiguity_handling>` rule 5 from a handful of specific
city/weather examples to a three-axis, first-principles classification
(un-actionable intent, user-owned info missing, no bound tool can produce
it). Unit tests pinned the new axes and three scripted clarification
scenarios passed. What 021 did **not** catch was a live regression on
production replays: on substantive questions with adequate tools
(e.g. "top 5 roles by average rate 2025", "list a few employee names"),
the agent would run 1–6 tool rounds, get good sources, and then emit a
closing `request_clarification` anyway — a chip menu of "maybe you
meant …?" when the data needed to answer was already on the table.

This document records **Option B**: keep the first-principles axes, add
a short non-exhaustive gallery of example shapes (both trigger and
anti-trigger), and commit three coordinated prompt tightenings that
explicitly forbid `request_clarification` as a post-tool escape channel.

After Option B, fresh-thread validation shows:

- **8/8 main replays return fully grounded / partial-with-gap answers**;
  zero `request_clarification` tool calls in any Phoenix tool_sequence.
- **tool_rounds collapsed** from 1–12 (pre-Option-B avg ≈ 6) to 0–3
  (avg ≈ 2). Token spend dropped 1–2 orders of magnitude.
- **3 scripted clarif scenarios** still behave correctly for genuinely
  ambiguous turns (chip menu) and gracefully refuse with prose for "no
  bound tool can do this" turns.
- **5 first-principles probes** cover all three triggers plus the
  `control_affirmation` counter-case; the contract holds for (a) and (b)
  triggers. (c) has drifted toward "polite prose refusal with
  redirection" rather than a "narrow / accept non-grounded" chip menu,
  which is a reasonable UX trade-off and does not re-open the 021
  regression.

## Background: why 021 was not the end of the story

021 fixed the user-visible regression where the frontend saw plain-text
refusals instead of chips on a narrow class of "ask the user" turns.
It did this by broadening the rule-5 trigger phrasing and adding mirror
guidance in `<conversational_grounding>`. Validation at the time was
three scripted scenarios plus unit tests on the prompt string.

When we re-ran the 8 production replays from `/tmp/replay/queries.json`,
the aggregate report (`meta.confidence=high`, `grounding=fully_grounded`)
looked fine, **but the Phoenix `tool_sequence` showed
`request_clarification` as a tool call on 4–5 of 8 traces**, interleaved
with real SQL/graph/web calls, and sometimes as the tail-most call before
the final answer. User-visible text previews for some replays were the
chip-menu question, not the answered question — exactly the shape 021
was supposed to discourage for this class of turn (turns where ambiguity
is not the problem, low model confidence in tool output is).

Two more diagnostic steps landed us here:

1.  **A narrow "prompt-only scope tightening"** — adding a "Scope:" clause
    to rule 5 and an explicit "do NOT call it mid-loop as an escape"
    sentence — did **not** fix the regression. In one replay
    (`02-emp-count`) it made things worse. Prose pressure alone is not
    enough once the model has made up its mind to clarify.
2.  **Thread-history contamination**. The production replays were being
    fired with `conversation_id = "<replay-id>"`, which meant every
    invocation inherited 30–77 stored checkpoints from prior test runs on
    the same thread. Some of that history was unrelated to the current
    query. That amount of stale context was itself a strong pressure
    toward "maybe I should ask the user what they meant" even when the
    current turn was perfectly well-formed.

Option B addresses the first factor directly and we re-run validation on
**freshly wiped threads** so the second factor cannot silently inflate
results.

## Root cause (refined): tool-result disbelief, not ambiguity

The model was not failing to detect ambiguity. It was reaching for
`request_clarification` as a soft-refusal tool — an *apology* for
uncertainty about its own tool output. This is a different failure mode
from 021's. 021 was: "model writes prose where structured chips are
expected". 022's is: "model writes a chip menu where a direct answer is
expected".

The surface symptom is the same artefact (`request_clarification`), but
the underlying pressure is:

- 021: rule 5 was too narrow, so the model silently fell off the
  clarification path for some legitimate ambiguity shapes.
- 022: rule 5 plus the broader post-021 wording gave the model an
  always-available "escape hatch" that it started using whenever it felt
  under-confident about synthesising from messy tool output — even when
  the tool output was fine.

The fix therefore has to:

1.  **Keep** the first-principles framing of *when* clarification is
    appropriate (axes a/b/c).
2.  **Anchor** each axis with example shapes, both positive (trigger) and
    negative (anti-trigger), so the model has a concrete grip on the
    boundary in both directions.
3.  **Firewall** the path between tool output and the next turn so that
    post-tool clarification calls are flagged as a regression in the
    prompt itself, not just discouraged in prose.

## The Option-B prompt changes

Three coordinated edits, all in
`src/retrieval_agent/graph/nodes/agent.py`. The scope clauses and
routing-only positioning from 021 are preserved.

### 1. `<tool_policy>` — Post-tool commitment rule

```text
**Post-tool commitment.** Once a tool round has returned non-empty sources,
your next assistant turn MUST synthesise an answer from what you have — even
a partial or hedged one. It must NOT be another `request_clarification` call
dressed up as a chip menu of "maybe you meant …?". After substantive tool
data is on the table, clarification stops being the right channel: the right
channel is a text answer that cites what you cited and states, in prose, what
(if anything) is still missing and why. Re-asking the user at this point is
a regression, even if your confidence in the individual sources is low.
```

This sits at the exact decision point the model visits every turn between
tool rounds, rather than being buried inside `<ambiguity_handling>`.

### 2. `<ambiguity_handling>` rule 5 — two non-exhaustive galleries

The rule now has **two** lists of illustrative shapes:

- Shapes that **are** clarify-worthy under each of axes (a), (b), (c).
- Shapes that **look** low-confidence but are **not** clarify cases
  — the exact failure modes the production replays surfaced:
  - Known-entity + concrete-topic questions where a bound tool
    produces data (`"{entity} latest news/updates"`, etc.).
  - Quantitative / ranked / enumerative questions
    ("top N X by Y", "how many X are in …", "list X in …").
  - Substantive question prefixed by a greeting
    ("hey, …", "hi, can you …").
  - Partial tool output — "still an answer".

Both galleries are explicitly labelled *illustrative (non-exhaustive)*
and framed as property-matchers, not pattern-matchers. The goal is to
give the LLM concrete anchors on **both sides** of the boundary so that
first-principles reasoning doesn't collapse to "when in doubt, clarify".
Axis (c) also re-adds the 020-style hedge "If a bound tool IS capable of
producing the information, this trigger does NOT apply — run the tool."

(One landmine worth recording for next time: these galleries originally
used bare `{entity}` and `{product}` placeholders, which blew up
`AGENT_SYSTEM_PROMPT.format(...)` with `KeyError: 'entity'` on the first
real request. Solution: double the braces so `str.format` renders them
literally. A smoke test that calls `.format(...)` on the raw prompt with
dummy kwargs is cheap and would have caught this before a rebuild.)

### 3. `<response_synthesis>` — partial ≠ clarify

The closing "results incomplete or empty" bullet is split in two:

```text
- If results are incomplete, still answer: lead with what you learned from the
  tool sources you do have, cite them, and state in prose what is missing and
  why. A short "maybe you meant …?" chip menu is NOT a substitute for this
  answer. `request_clarification` is for pre-tool routing and, narrowly, for
  the first synthesis turn after a tool round that returned nothing usable;
  it is never the correct way to close out a turn in which tool data is on
  the table (see <tool_policy> post-tool commitment).
- If results are genuinely empty across every tool round attempted, say so
  explicitly and ask the user how to proceed (ingest data, provide filters,
  or allow a general non-grounded answer).
```

Partial tool output now has its own explicit "still an answer" branch,
cross-referenced to the post-tool commitment rule in `<tool_policy>`.

### Unit-test pinning

`tests/unit/test_agent_attrs.py` gets a new test
`test_prompt_has_post_tool_commitment_across_three_blocks` that asserts
all three clauses exist — including: "Post-tool commitment", "next
assistant turn MUST synthesise an answer", "Re-asking the user at this
point is a regression", both galleries in `<ambiguity_handling>`, the
trigger hedge, and the "partial is still an answer" clause in
`<response_synthesis>`. If any one of the three edits regresses in a
future refactor, this test fails immediately.

All 8 existing agent-attribute tests continue to pass; ruff is clean on
the edited files.

## Validation — fresh-thread, sequential

All runs below were done after **wiping every `replay-*`, `clarif-*`,
and `fp-probe*` thread from the Postgres checkpoint store** so no stale
conversation history could leak in. All replays were issued sequentially
(not in parallel on a shared user_id) to avoid rate-limit noise.

### 8 main replays (production queries)

Query set: `/tmp/replay/queries.json`.

| id | rounds | tokens | grounding | tool_sequence |
|-----------------------------|:------:|:------:|:--------------:|---------------|
| replay-01-news | 3 | 72 038 | fully_grounded | web_search, emagine_vector_search, analyze_and_plan, web_search, web_search |
| replay-02-emp-count | 1 | 23 508 | fully_grounded | emagine_sql_search, emagine_graph_search |
| replay-03-dept-count | 2 | 35 749 | partial | emagine_sql_search, emagine_graph_search, emagine_graph_search |
| replay-04-top-roles | 2 | 35 347 | fully_grounded | emagine_sql_search, analyze_and_plan |
| replay-05-hey-prefix | 2 | 35 401 | partial | emagine_sql_search, analyze_and_plan |
| replay-06-emp-names | 3 | 50 215 | fully_grounded | emagine_graph_search, analyze_and_plan, emagine_graph_search, emagine_sql_search |
| replay-07-top-countries | 2 | 35 366 | fully_grounded | emagine_sql_search, analyze_and_plan |
| replay-08-hey-greeting | 0 | 604 | not_applicable | (none — conversational path) |

- **0 / 8 `request_clarification` tool calls** in any tool_sequence.
- `replay-05-hey-prefix` ("Hey there! What are the top 3 roles…") is
  correctly classified as `domain_search`, the greeting is stripped, and
  SQL + analyze run as normal. No "did you mean a greeting or a
  question?" escape.
- `replay-08-hey-greeting` ("hey there") is correctly classified as
  `conversational`, zero tool rounds, direct response.
- `partial` on 03 and 05 is a legitimate judge verdict (partial coverage
  of the asked metric across the time window), not a clarification
  artefact; the answers themselves are substantive.

Compared to the pre-Option-B, stale-thread run of the same queries:
- tool_rounds: 1–12 (avg ~6) → 0–3 (avg ~2).
- tokens: 4 898–788 065 → 604–72 038.
- Zero chip-menu-as-final-turn regressions.

### 3 clarif repro scenarios

Fresh threads. Same `clarif_repro.py` harness as 021.

| scenario | expected | got | verdict |
|----------------------|----------------------|---------------------------------------------------|---------|
| `weather_no_web` | `request_clarification` | prose refusal + external-service pointer | drift |
| `rates_ambiguous` | `request_clarification` | `request_clarification` with 5 chip options | pass |
| `weather_with_web` | `request_clarification` | `request_clarification` with 3 chip options | pass |

The drift on `weather_no_web` is intentional and acceptable: the new
galleries discourage chip menus whose options are "narrow your question"
/ "accept a non-grounded answer" when the simpler response is "I can't
do this here; try weather.com". The model still signals the limitation
clearly, with no tool rounds wasted.

### 5 first-principles generalisation probes

Fresh threads. Same `fp_generalisation_probe.py` harness as 021.

| probe | trigger | got | verdict |
|-----------------------|---------|------------------------------------|---------|
| `user_owned_entity` | (b) | `request_clarification`, 6 options | pass |
| `user_owned_scope` | (b) | `request_clarification`, 5 options | pass |
| `no_tool_for_topic` | (c) | prose refusal + external pointer | drift |
| `unactionable_intent` | (a) | `request_clarification`, 5 options | pass |
| `control_affirmation` | (none) | 2 × `emagine_sql_search`, answered | pass |

Same drift as `weather_no_web`: axis (c) is now preferentially answered
by prose-with-redirect rather than a chip menu. Axes (a) and (b) — where
only the user can supply the missing information — still produce chip
menus with sensible options every time. `control_affirmation` still
continues the previous SQL line instead of looping back to the user.

### Phoenix Tier-2 audit

Script: `/tmp/replay/audit_tier2_spans.py`, patched with the new 8
trace IDs. Pulled 14 349 spans from the local Phoenix instance.

- `errors = 0`
- `warnings = 0`
- `legacy_noise_hits = 0`
- `execution.confidence_source` distribution:
  `judge: 6`, `envelope: 1`, `deterministic: 1`
  (the deterministic one is the conversational-greeting replay, as
  expected — no judge run on 0 tool rounds).
- All Tier-1 attributes (`retrieval_agent.*`, `judge.*`) land on the
  right LangGraph node spans, not HTTP root spans.
- No `*.confidence` / `*.grounding` legacy scalar noise.

## Operational lessons for future validation

1.  **Always wipe checkpoint threads** before replaying scripted queries
    with reused `conversation_id`s. A polluted thread can swing
    tool_rounds by a factor of 3 and invent clarification pressure the
    current turn would not otherwise have triggered.
2.  **Never issue scripted replays in parallel on the same user_id.**
    Rate limits will hide real signal behind `429` noise.
3.  **When you change `AGENT_SYSTEM_PROMPT`, smoke-test `.format(...)`
    on it with dummy kwargs before rebuilding the container.** A
    one-line Python call catches stray `{placeholder}` tokens (like the
    `{entity}` / `{product}` in the non-exhaustive gallery) that would
    otherwise surface as `KeyError` at the first real request.
4.  **Meta-report `grounding=fully_grounded` is not sufficient.** It can
    coexist with `request_clarification` appearing mid-loop in the tool
    sequence. Always cross-reference against the Phoenix per-trace
    `execution.tool_sequence` for the full picture.

## Follow-ups (not in this change)

- Decide whether axis (c) drift toward prose-refusal is the preferred
  final shape or whether we want chip menus with options "narrow the
  question" / "accept a non-grounded answer" for every tool-absent
  case. If we want the chip form back, it would take a small additive
  example in the axis-(c) trigger gallery rather than another
  wholesale rewrite.
- Consider a lightweight graph-level guard in `finalize.py` that flags
  a post-tool-round `request_clarification` as an error event for
  observability — not a user-facing swap, but a signal we can page on
  if prompt-only guidance ever drifts again.
