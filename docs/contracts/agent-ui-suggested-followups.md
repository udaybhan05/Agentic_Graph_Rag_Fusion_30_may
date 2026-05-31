# AG-UI Contract — `suggested_followups`

**Owner:** retrieval-agent
**Consumers:** glass-box-fe (chip renderer), glass-box-be-nest (pass-through)
**Status:** active — replaces the prior `suggest_followups` tool-call event
**Last updated:** 2026-04-21

---

## Overview

At the end of every **substantive tool-using turn**, the agent now emits
**2–3 follow-up question strings** as a first-class field on the
`PublicState` snapshot. The frontend renders them as clickable chips;
clicking a chip sends a brand-new user message verbatim.

This replaces the previous design where the agent called a
`suggest_followups` tool and the FE parsed the tool-call event. That
design had three downstream problems (ToolMessage pollution of
judge/finalize/distillation; every turn paying an extra Sonnet tool-call
round-trip; LLM compliance burden for skip conditions). The new design
runs a cheap, off-path generator in parallel with the existing judge and
writes its output into the final state snapshot.

**Net change for the FE:** stop listening for `TOOL_CALL_*` events named
`suggest_followups`. Start reading `suggested_followups` from the final
`STATE_SNAPSHOT` event on `/copilot`. Chip rendering logic is otherwise
unchanged.

---

## Wire format

### Field

```ts
// On PublicState (delivered via AG-UI STATE_SNAPSHOT events)
interface PublicState {
  query: string;
  messages: Message[];
  errors: string[];
  execution_meta: ExecutionMeta;
  suggested_followups: string[];   // NEW
}
```

### Contract on `suggested_followups`

| Property | Value |
|---|---|
| Type | `string[]` |
| Length | `0` (turn skipped or generator failed) or `2`–`3` (success) |
| Item shape | Plain question text — no markdown, emojis, quotes, numbering |
| Item max length | `200` characters (schema-enforced at the agent) |
| Ordering | Arbitrary — render in array order |
| Mutation | Populated once by `finalize_node`; never updated afterwards |

**When the field is present but empty (`[]`)**, the turn either was
non-substantive (greeting/clarification/error/etc.) or the generator
timed out/failed. The FE should render no chips in either case — do not
fall back to markdown parsing of the assistant message, that was the
legacy behaviour and the agent no longer emits such markdown.

**The field is always present** on the final `STATE_SNAPSHOT`. It is
never omitted; an absent field indicates an agent-side bug and should
be treated the same as an empty list.

### Example — success path

```json
{
  "query": "What is the Java contractor rate in the Netherlands?",
  "messages": [ /* ... */ ],
  "errors": [],
  "execution_meta": { /* confidence, grounding, tokens, ... */ },
  "suggested_followups": [
    "How does the rate compare to Germany?",
    "What about senior Python contractors in the same market?",
    "Is there seasonality in Q4?"
  ]
}
```

### Example — skipped turn

```json
{
  "query": "hi there",
  "messages": [ /* ... */ ],
  "errors": [],
  "execution_meta": { /* conversational intent */ },
  "suggested_followups": []
}
```

---

## When does the agent emit chips vs. skip?

Skip conditions are **deterministic**; they are checked against state
before the generator is dispatched. The FE never has to reason about
them — just render what's in the array.

| Condition | `suggested_followups` | Reason |
|---|---|---|
| Normal substantive turn, retrieval returned sources | `string[]` of 2–3 | Happy path |
| User said "hi" / "thanks" / pure social | `[]` | `conversational_gate` skipped |
| Agent called `request_clarification` | `[]` | Turn blocked on user input; chips would race the clarification card |
| Agent answered without calling any tool | `[]` | No retrieval to pivot off |
| Turn accumulated an error | `[]` | Don't suggest drill-downs on failed turns |
| Final answer text was empty | `[]` | Nothing to ground suggestions in |
| Generator disabled by config | `[]` | Ops killswitch `GENERATION__FOLLOWUPS__ENABLED=false` |
| Generator timed out or failed | `[]` | `FollowupsConfig.timeout_ms` exceeded or provider raised |

Phoenix emits a `followups.skip_reason` span attribute for every turn
(`""` on the happy path, otherwise one of `disabled`, `no_final_answer`,
`conversational_gate`, `no_tool_rounds`, `clarification_pending`,
`errors_present`, `timeout`, `exception`). Useful for the FE if you want
to distinguish "intentionally skipped" from "tried and failed" — but the
render logic is the same either way.

---

## FE integration checklist

**Required changes in [glass-box-fe](/glass-box-fe):**

- [ ] Read `suggested_followups` from the final `STATE_SNAPSHOT` event.
  - The current code path for `execution_meta` is the right template —
    same event, same parsing shape, just another field on the object.
- [ ] Remove any listener / switch on the tool name `suggest_followups`
  in `TOOL_CALL_START` / `TOOL_CALL_ARGS` / `TOOL_CALL_END` handling.
- [ ] Remove the line in the persona prompt at
  `src/features/chat/config/constants.ts:25` that instructs the model
  to *"After answering, suggest 2-3 natural follow-up questions the
  user might want to explore."* If this line stays, the model may
  produce markdown-formatted suggestions in the answer body *in
  addition to* the structured chips, giving the user a duplicated list.
- [ ] Render each array element as a chip. Clicking a chip sends that
  **exact string** as the next user message. No transformation,
  prefixing, or editing on the FE side.
- [ ] When `suggested_followups.length === 0`, render no chip row at
  all (no empty container, no placeholder).
- [ ] Confirm the chip container handles 2- and 3-item states
  gracefully (prior version always emitted 3; the new one can return 2).

**No proxy BE changes required.** `suggested_followups` rides the
existing AG-UI state-snapshot pass-through in
[glass-box-be-nest](/glass-box-be-nest); there is no schema filter to
update.

**Legacy event cleanup.** The agent will no longer emit
`TOOL_CALL_START { tool_name: "suggest_followups" }` or its siblings.
If the FE still listens for them, those listeners become dead code and
should be removed in the same release.

### XSS note

`suggested_followups` contains LLM-generated strings — treat as
untrusted. The FE MUST render them as plain text, never as raw HTML.
Strings never contain markdown / emoji / quotes by contract, but
defence-in-depth plain-text rendering is still the right default.

---

## Release coordination

Three repositories, single release:

| Order | Repo | Change |
|---|---|---|
| 1 | `langgraph-retrieval-agents` | **This PR** — adds the state field, removes the tool. Backwards-compatible: old FE clients receive `suggested_followups: []` and nothing breaks, they just lose the chips. |
| 2 | `glass-box-be-nest` | Verify no tool-allowlist strips the new state field. No code change expected. |
| 3 | `glass-box-fe` | Switch chip renderer from `TOOL_CALL_ARGS` to `PublicState.suggested_followups`; remove the persona-prompt line. |

**Ship order matters because of UX, not correctness:**

- Agent-before-FE: FE keeps listening for the old tool event, finds
  nothing, renders no chips. Users lose the feature until the FE ships.
  No crashes.
- FE-before-agent: FE reads `suggested_followups` which doesn't exist
  yet on old agent responses → renders no chips. No crashes.

Either order is safe; **agent-before-FE is preferred** so the new UX
lands as soon as the FE deploy completes.

---

## Agent-side configuration (ops reference)

Defined in [`configs/generation.yaml`](/configs/generation.yaml) under
`generation.followups`. Non-exhaustive knobs:

| Key | Default | Effect |
|---|---|---|
| `enabled` | `true` | Master kill-switch. Set `false` to force `[]` on every turn. |
| `model` | `vertex_ai/gemini-2.5-flash` | LiteLLM model id. Pick a cheap/fast one — this is summarisation, not reasoning. |
| `timeout_ms` | `6000` | Hard wall-clock cap for the parallel call. Runs alongside the judge so this doesn't extend user latency beyond what the judge already costs. |
| `max_prompt_chars` | `20000` | Prompt-budget ceiling. Overflow triggers the same halving loop as the judge. |

All knobs are env-overridable via the usual `GENERATION__FOLLOWUPS__*`
prefix — e.g. `GENERATION__FOLLOWUPS__TIMEOUT_MS=4000` to tighten the
budget in staging.

### Fixed contract (not configurable)

| Property | Value | Why not a knob |
|---|---|---|
| Suggestion count | **2–3 items** | Enforced by the Pydantic schema Instructor validates the LLM output against. Widening via config without editing the schema would produce silent `ValidationError` → empty suggestions. |
| Per-item length | **≤ 200 chars** | Same reason — schema-level validator. |

Changing either requires a code change in `graph/nodes/followups.py`
(the `_MIN_SUGGESTIONS` / `_MAX_SUGGESTIONS` / `_MAX_CHARS_PER_SUGGESTION`
constants) *and* a coordinated FE update to the chip renderer.

---

## Open questions / future work

- **Localization.** Suggestions are generated in the language the agent
  answered in; no explicit locale plumbing. If the FE needs a fixed
  language, add a locale hint to the generator prompt in a follow-up.
- **Deduplication across turns.** The generator doesn't currently know
  what chips were shown on the previous turn, so it may repeat. Low
  priority — clicking any chip ends the current turn, so the repeat is
  only visible if the user scrolls back.
- **Persistence.** The field is not stored as a first-class column in
  the conversations table; it lives on the turn's `STATE_SNAPSHOT` in
  the AG-UI stream log. If the FE needs historical chips for replay,
  coordinate a storage addition — not currently in scope.
