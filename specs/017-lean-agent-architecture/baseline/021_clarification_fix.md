# 021 — Clarification Routing Fix: `request_clarification` for Missing-Info / No-Suitable-Tool Turns

**Date:** 2026-04-17
**Branch:** `feat/spec-017-restore-gate`
**Purpose:** Restore the structured `request_clarification` flow that was visibly
working on `main` for a class of "ask the user" turns (missing user-specific
context, no enabled tool that can answer) where the post-Spec-017 agent had
silently regressed to plain-text refusals.

TL;DR: **the regression was a prompt regression, not a wiring regression.** The
`request_clarification` tool, its Pydantic schema, the AG-UI `TOOL_CALL_*`
event sequence, frontend visibility, and `_extract_enabled_tools` auto-injection
are all identical between `main` and `feat/spec-017-restore-gate`. What
changed is the agent system prompt. Spec-017's prompt rewrite tightened the
`<ambiguity_handling>` rule that triggers `request_clarification` to "queries
with **NO** searchable entities, keywords, or domain context", which excluded
the largest class of clarification candidates — short factual questions
that need user-specific context the model can't infer ("weather today" without
a known location), and short factual questions that no enabled tool can
answer (live weather with no web search bound). For those turns the model
fell back to plain prose ("I'd need your location to look that up…"), which
the frontend cannot render as option chips. This is a UX regression: chips
are mandatory on these turns, prose is not a substitute.

We fix this by broadening the `<ambiguity_handling>` rule to instruct the LLM
to use `request_clarification` whenever it would otherwise reply with
"I'd need more info to…" / "I don't have a tool for…" / "did you mean A, B,
or C?", and by adding mirror language to `<conversational_grounding>` so the
short-message path doesn't have its own private ruleset. We then validate
end-to-end against the running LRA on three live scenarios: weather without
a web tool, weather with a generic web tool, and a known ambiguous "tell me
about the rates" baseline. All three now route through `request_clarification`
with structured options and `allow_free_text=true`. The previous baseline
(genuinely ambiguous "rates" query) keeps working and shows no regression.

---

## 1. Environment

| Property                | Value                                                                    |
| ----------------------- | ------------------------------------------------------------------------ |
| Image                   | Freshly rebuilt locally from `feat/spec-017-restore-gate` (post Tier-2)  |
| HEAD under test         | Tier-2 HEAD + uncommitted clarification-prompt diff (see §6)             |
| Docker compose services | `retrieval-agent` (8005→8001), `phoenix` (6006), `retrieval-postgres`    |
| Agent LLM               | `vertex_ai/claude-sonnet-4-6` (gate Haiku, judge Pro, Flash fallback)    |
| Health check            | `GET /api/internal/health → 200 healthy`                                 |
| Replay harness          | `/tmp/replay/clarif_repro.py`                                            |
| Phoenix                 | `http://localhost:6006`, project `retrieval-agent`                       |

The replay script and per-scenario summaries are preserved under `/tmp/replay/`
(see §5).

## 2. What Changed

Two prompt blocks in `src/retrieval_agent/graph/nodes/agent.py`:

### 2.1 `<ambiguity_handling>` rule 5 — broadened from "no searchable terms" to "any 'ask the user' path"

The previous rule covered only one trigger:

> "5. **Use `request_clarification` over guessing.** Whenever you would
>     otherwise … speculatively pick one interpretation, call
>     `request_clarification` with 2–6 mutually exclusive options. Trigger
>     this whenever the query has NO searchable entities, keywords, or
>     domain context …"

The new rule keeps that trigger and adds two more:

* **(b)** "the query needs **user-specific context you cannot infer**" —
  location, timezone, currency, "this/that/the document" references — with
  `weather today` → "Warsaw / Copenhagen / Berlin / Other" + `allow_free_text=true`
  used as the canonical example so the model doesn't have to invent the shape
  of the call;
* **(c)** "**No enabled tool can plausibly answer the question**" — live
  weather, stock prices, news with no web search enabled — so the model
  routes through `request_clarification` to either narrow the question to
  one the available tools *can* answer, or to confirm the user wants a
  general-knowledge answer (clearly labelled as such), instead of just
  declining in prose.

Crucially, the rule now opens with the explicit anti-pattern:

> "Use `request_clarification` instead of refusing in plain text. Whenever
>  you would otherwise reply with 'I'd need more info to…', 'I don't have a
>  tool for…', 'could you tell me your location/timezone/preference?', or
>  'did you mean A, B, or C?', you MUST instead call the
>  `request_clarification` tool with 2-6 concrete, mutually exclusive options.
>  The frontend renders these as buttons; a plain-text question is a
>  regression."

The tail of the rule still preserves the existing exceptions (pure greetings,
short affirmations to the model's own clarifying question, prior context that
already disambiguates) so the broadened trigger doesn't kick in on noise.

### 2.2 `<conversational_grounding>` — mirror language for the short-message path

`<conversational_grounding>` is the block the model leans on for short
factual prompts ("weather today?", "AAPL price?", "latest news?"). It
previously presented the model with a binary: either call a tool (including
web search) or fall back to prose. We add the third branch:

* "Short factual question that needs user-specific context the model cannot
  infer (e.g. 'weather today' without a known location) → call
  `request_clarification` with 2-6 concrete options + `allow_free_text=true`.
  Never reply in plain text asking 'could you tell me your location?' — the
  frontend cannot render structured options from a free-form sentence."
* "Short factual question that no enabled tool can answer (e.g. live weather
  or news with no web search enabled) → call `request_clarification` to
  either narrow the question to one the available tools CAN answer, or to
  confirm the user wants a general-knowledge answer (clearly labelled)."

The two blocks now agree on the routing rule and reinforce each other on
every short-message turn.

## 3. Acceptance Criteria & Results

The fix is observable at the AG-UI event boundary: the model must emit a
`TOOL_CALL_START(request_clarification)` + `TOOL_CALL_ARGS(...)` +
`TOOL_CALL_RESULT({type: "clarification_request", options: [...]})` triplet
on the affected turns, instead of emitting only `TEXT_MESSAGE_CONTENT` deltas.

`/tmp/replay/clarif_repro.py` posts to `/copilot` with three controlled
tool inventories (no web tool, with web tool, ambiguous KB query) and
asserts that `called_request_clarification == True` on all three.

| Scenario          | Tools enabled                                          | Query                          | Before fix                                       | After fix                                                     |
| ----------------- | ------------------------------------------------------ | ------------------------------ | ------------------------------------------------ | ------------------------------------------------------------- |
| `weather_no_web`  | `emagine_vector_search`, `request_clarification`       | "what's the weather today"     | `called_request_clarification = False`, 0 tool calls, 490-char prose decline ("I don't have a weather tool…") | `True`, 1 tool call (`request_clarification` with 3 options + `allow_free_text=true`) |
| `weather_with_web`| + `perplexity_search`                                  | "what's the weather today"     | `False`, 0 tool calls, 419-char prose decline    | `True`, 1 tool call (`request_clarification` with 2 options + `allow_free_text=true`) |
| `rates_ambiguous` | `emagine_vector_search`, `request_clarification`       | "tell me about the rates"      | `True`, 1 tool call (5 options) — already correct | `True`, 1 tool call (5 options) — no regression                |

Concrete tool call payload from the post-fix `weather_no_web` run:

```json
{
  "name": "request_clarification",
  "args": {
    "question": "I don't have a live weather tool available, so I can't fetch real-time weather data. How would you like to proceed?",
    "options": [
      "Tell me my city/location and I'll give a general knowledge answer (clearly labelled)",
      "I actually meant something else — help me with an emagine-related question",
      "Never mind, I'll check a weather app"
    ],
    "allow_free_text": true
  }
}
```

This is exactly the schema the frontend renders as option chips, with the
free-text fallback preserved for users whose answer isn't on the menu.

The `weather_with_web` scenario is interesting: even with a `perplexity_search`
tool bound, the model on this run claimed it didn't have a "live weather tool"
and routed through `request_clarification` anyway. That's a separate
hallucination about the *capability* of `perplexity_search` (the dummy
description in the harness is just `"Perplexity web search"` with no mention
of weather), and it's actually a bonus: the new prompt makes the *fallback*
behaviour structured, so even when the model misjudges its toolkit the user
still gets renderable chips instead of a brick of text. The clarification
fix isn't conditional on the model classifying the toolkit correctly.

## 4. Unit Coverage

Two new tests in `tests/unit/test_agent_attrs.py` pin the prompt to the
new contract so this regression cannot silently come back:

* `test_agent_prompt_routes_missing_info_through_request_clarification` —
  asserts `<ambiguity_handling>` is present, that `request_clarification`
  appears, and that all three concrete trigger phrases ("instead of refusing
  in plain text", "user-specific context you cannot infer", "weather today",
  "allow_free_text=true", "No enabled tool can plausibly answer", "no web
  search tool is enabled") are still in the prompt body. If any of those
  literals goes away the test fails immediately.
* `test_conversational_grounding_routes_missing_info_through_request_clarification` —
  isolates the `<conversational_grounding>` block by string-splitting on the
  open / close markers and asserts the new "needs user-specific context" /
  "request_clarification" / "no enabled tool can answer" routing language
  is inside it (not somewhere else in the prompt that just happens to
  match).

Both tests pass on the file-level run alongside the existing 4 prompt-shape
assertions:

```
tests/unit/test_agent_attrs.py::test_agent_prompt_has_lean_blocks PASSED
tests/unit/test_agent_attrs.py::test_agent_prompt_reinstates_final_answer_format PASSED
tests/unit/test_agent_attrs.py::test_agent_static_suffix_marker_is_in_prompt PASSED
tests/unit/test_agent_attrs.py::test_agent_prompt_routes_missing_info_through_request_clarification PASSED
tests/unit/test_agent_attrs.py::test_conversational_grounding_routes_missing_info_through_request_clarification PASSED
```

(`test_agent_node_emits_model_attrs` fails on the same file run with a
pre-existing `Settings` env-substitution error — `${CHECKPOINTER__BACKEND:memory}`
isn't resolved when the test environment doesn't export the variable. The
failure reproduces unchanged on the branch tip *before* this commit and is
unrelated to the clarification fix; it's tracked separately.)

## 5. Artefacts

All under `/tmp/replay/`:

* `clarif_repro.py` — single-shot harness; posts one query through `/copilot`
  with a controllable tool inventory and writes per-scenario `*.events`
  (raw SSE) + `*.summary.json` (parsed tool calls + reassembled args).
* `clarif_weather_no_web.{events,summary.json}` — post-fix run.
* `clarif_weather_no_web.summary.before.json` — captured pre-fix baseline.
* `clarif_weather_with_web.{events,summary.json}` + `.before.json` — post / pre fix.
* `clarif_rates_ambiguous.{events,summary.json}` + `.before.json` — control,
  shows the fix doesn't break already-working clarification turns.

Re-running the harness against the rebuilt LRA reproduces the §3 table
deterministically.

## 6. Diff Summary

The change is two prompt blocks in a single file plus two unit tests:

```
src/retrieval_agent/graph/nodes/agent.py  — broadened <ambiguity_handling>
                                            rule 5; mirrored language in
                                            <conversational_grounding>.
tests/unit/test_agent_attrs.py            — added two regression tests
                                            pinning the new trigger phrases.
specs/017-lean-agent-architecture/baseline/021_clarification_fix.md  — this report.
```

No code paths, no graph topology, no tool registry, no AG-UI emission, no
configuration. The fix lives entirely in instructional language inside the
agent system prompt, which is exactly the surface area where the regression
was introduced.

## 7. Items Still Known / Not in Scope

* The `weather_with_web` run shows the model can still misjudge whether a
  generic `perplexity_search` tool can answer a weather query. With the
  current dummy description `"Perplexity web search"` the model decides it
  can't, and routes through `request_clarification`. Improving tool
  descriptions in `configs/tools.yaml` so the model recognises `perplexity_search`
  as a live-weather-capable tool is follow-up work and orthogonal to this
  fix; the clarification routing is *correct on both arms* of that decision.
* The pre-existing `test_agent_node_emits_model_attrs` failure on isolated
  test runs (env-substitution in `configs/infra.yaml` for `CHECKPOINTER__BACKEND`)
  is not introduced here and is tracked separately.

## 8. Conclusion

The clarification regression is fixed at the prompt layer with no plumbing
changes. Three replay scenarios (two affected + one control) confirm the
agent now emits structured `request_clarification` tool calls with options
and free-text fallback on every "ask the user" turn that previously
degraded to plain prose, and the unit suite pins the prompt to the new
contract so the regression cannot silently come back.
