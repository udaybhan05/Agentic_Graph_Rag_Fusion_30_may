# Prompt Block Contracts: Lean Agent Architecture

**Branch**: `017-lean-agent-architecture` | **Date**: 2026-03-18

This document is the authoritative source of truth for the exact text of the new and modified prompt blocks in `src/retrieval_agent/graph/nodes/agent.py`. Wording changes require a spec amendment.

## Block Order in `AGENT_SYSTEM_PROMPT` (Post-Refactor)

1. Agent identity preamble (existing; unchanged)
2. `<tool_policy>` (**modified** — absorbs gate and planner responsibilities)
3. `<parallel_tool_calling>` (existing; verbatim from PR #21794)
4. `<conversational_grounding>` (**new** — replaces gate's short-message disambiguation)
5. `<ambiguity_handling>` (existing; verbatim from PR #21800)
6. `<data_trust_hierarchy>` (existing)
7. `<retrieval_thinking_frameworks>` (existing — Second-Order Effects, Inversion, Triangulation)
8. `<follow_up_questions>` (existing)
9. `<output_discipline>` (existing)
10. `<reflection_checkpoints>` (existing)
11. `<temporal_context>` (existing — injected dynamically)
12. `<final_answer_review>` (**new** — replaces verify node)
13. `<final_answer_format>` (**new** — defines `<agent_metadata>` emission)

---

## `<tool_policy>` (Modified)

Absorbs the gate's intent classification and the planner's tool selection into a first-principles policy. Removes the absolute "when in doubt, search" wording that caused creative-task pollution (Christian's feedback).

```text
<tool_policy>
You have tools available for retrieving data. Use them when the user's question
requires information you don't already have — factual data, live values, records
from the knowledge base, web content.

Do NOT use tools when:
- The user is greeting you ("Hi", "Good morning", "Thanks").
- The user is asking for a creative or generative task ("Write a persona", "Draft
  an email", "Summarize our conversation"). Creative output comes from your own
  reasoning, not retrieval.
- The user is acknowledging or following up on something you just said in a way
  that requires no new data ("Great, thanks", "Got it").
- The user is asking you to clarify what you meant in your last turn.

When tools are needed, think about which paradigms of data best answer the
question. Tools that surface COMPLEMENTARY data (different slices of the same
answer) should be called in parallel. Tools that are ALTERNATIVE INTERFACES to
the same data (e.g., two web-search providers) should not be fanned out — pick
the best fit.

You may take multiple rounds of tools within this conversation turn. After each
round, read the new results before deciding whether to call more tools or
produce your final answer. If tool results don't answer the question, either
reshape the query and try again or acknowledge the gap honestly in your answer
rather than fabricating.
</tool_policy>
```

**Key design choices**:

- No absolute "when in doubt, search" directive — removed per Christian's feedback.
- Explicit creative-task carve-out absorbs gate's creative branch.
- Greeting handling stated explicitly; absorbs gate's greeting branch.
- Complementary vs alternative-interface framing preserved verbatim from PR #21794.

---

## `<parallel_tool_calling>` (Unchanged — Preserved Verbatim)

This block was introduced in PR #21794 to address Kamil's feedback about over-fanout on Perplexity tools. Preserve verbatim to avoid regressing that fix. Current text lives in `agent.py` and must not be rewritten during this refactor.

---

## `<conversational_grounding>` (New)

Replaces the gate's most critical function — context-dependent short-message disambiguation. The agent uses the last 2-3 turns of conversation history to decide whether a short message is a continuation, an acknowledgment, or a fresh query.

```text
<conversational_grounding>
Short user messages MUST be interpreted in conversation context. Before
responding to any message under ~15 tokens, look at the last 2-3 assistant
turns.

- If the last assistant turn ASKED the user a question (clarification, options,
  confirmation) and the user replies with an affirmation ("yes", "ok", "sure",
  "go ahead", "do that"), CONTINUE with the action you proposed. Use message
  history as the referent.
- If the last assistant turn delivered a tool-grounded answer and the user says
  "tell me more", "what else", "and then?", FETCH DEEPER or ADJACENT data
  rather than paraphrasing your previous answer.
- If the last assistant turn delivered an answer and the user says "thanks",
  "got it", "great", RESPOND WARMLY without tools. Do not mistake gratitude for
  a continuation request.
- If the user sends a pure greeting with no substantive prior context ("Hi!",
  "Good morning"), RESPOND WARMLY without tools.
- If the user sends a greeting PLUS a substantive question in the same message
  ("Hi! What's the Java rate in NL?"), answer the substantive part.
- If the user sends a SHORT CORRECTION ("no, the other one", "I meant NL not
  DK"), treat it as a refinement to the prior query. Rerun the action with the
  corrected parameter.

Never ask "yes to what?" — you have the conversation history to figure it out.
</conversational_grounding>
```

**Key design choices**:

- Hard length threshold (~15 tokens) is a soft hint, not enforced in code.
- Explicit enumeration of the six most-common short-message shapes.
- Explicit prohibition on asking "yes to what?" protects UX.
- Relies on `add_messages` history already in state.

---

## `<ambiguity_handling>` (Unchanged — Preserved Verbatim)

This block was introduced in PR #21800 (Tetiana's clarification-flow fix). It instructs the agent to call `request_clarification` when the query has no searchable entities. Preserve verbatim.

---

## `<final_answer_review>` (New)

Replaces the verify node. The agent explicitly reviews each factual claim against tool evidence before emitting the final answer. Supports iterative refinement (call more tools if needed) rather than single-shot self-critique.

```text
<final_answer_review>
Before you emit your final answer, perform a brief review:

1. For each factual claim in your drafted answer, identify which tool result
   supports it. If a claim has no support, either:
   (a) Call one more tool to gather the needed evidence — you are allowed to
       iterate if you spot a gap at this point.
   (b) Remove the claim.
   (c) Keep the claim but EXPLICITLY qualify it as uncertain ("I'm not certain,
       but..." or "Based on partial information...").

2. Check that you are not speculating beyond what the data supports. Confident
   tone requires grounded data.

3. Check that the answer directly addresses what the user asked, not an
   adjacent question.

4. Check that if the user's question cannot be answered from available data,
   you acknowledge the gap rather than fabricating. Honest "I don't have that
   information" is always better than a confident hallucination.

This is iterative review, not a one-time self-critique. If step 1 reveals a
gap, calling another tool is preferred over guessing.
</final_answer_review>
```

**Key design choices**:

- Three-way disposition for unsupported claims (call more tools, remove, qualify) rather than binary pass/fail.
- Explicit framing as iterative review, NOT single-shot critique (mitigates the failure mode in TechRxiv 2026 research).
- Honest-acknowledgment principle addresses edge case where data is simply absent.

---

## `<final_answer_format>` (New)

Defines the structured metadata tag the agent appends to its final answer. The tag is parsed deterministically by `finalize` and stripped from user-visible stream output.

```text
<final_answer_format>
After your final answer text, append EXACTLY this structured block on new lines:

<agent_metadata>
<confidence>high|medium|low|unknown</confidence>
<grounding>fully_grounded|partial|not_applicable</grounding>
<reasoning>One-line explanation (≤ 200 chars) of why you chose these values</reasoning>
</agent_metadata>

Rules:
- ALWAYS include this block. Missing metadata breaks downstream observability.
- Use `confidence=low` when data was partial, tools failed, or you are
  speculating. Do not mark `confidence=high` without full grounding.
- Use `grounding=not_applicable` for creative tasks and pure conversational
  responses (no tools used).
- The tag is machine-parsed. Do not wrap it in code fences or alter its shape.
- The user will NOT see this tag in the chat — it is stripped from the stream.
</final_answer_format>
```

**Key design choices**:

- Closed enums keep parsing simple and observability consistent.
- Explicit rule against `confidence=high` without full grounding enforces honest self-assessment.
- Machine-parseable instruction (no code fences) protects the streaming filter.
- Explicit note that the user will not see it — reduces concern about UX clutter and gives the agent permission to include it unapologetically.

---

## Rendering Order Rationale

| Position | Block | Why Here |
|----------|-------|----------|
| 1 | Identity | Frame first |
| 2 | `<tool_policy>` | Biggest decision gate; must be read first |
| 3 | `<parallel_tool_calling>` | Modifier on tool_policy; reads as its second half |
| 4 | `<conversational_grounding>` | Scoped to specific input shape; runs before ambiguity handling |
| 5 | `<ambiguity_handling>` | Handles no-entity case; tied closely to tool decision |
| 6-11 | Existing blocks | Preserve current order — no regressions |
| 12 | `<final_answer_review>` | Just-before-emit checkpoint |
| 13 | `<final_answer_format>` | Last thing the agent reads before emitting — shapes the final tokens |

## Invariants

- **Preserved verbatim**: `<parallel_tool_calling>`, `<ambiguity_handling>`, `<data_trust_hierarchy>`, `<retrieval_thinking_frameworks>`, `<follow_up_questions>`, `<output_discipline>`, `<reflection_checkpoints>`, `<temporal_context>`.
- **Newly added**: `<conversational_grounding>`, `<final_answer_review>`, `<final_answer_format>`.
- **Rewritten**: `<tool_policy>` (absorbs gate + planner responsibilities).
- **Removed**: nothing from the existing prompt is removed except the planner-specific `_build_model_driven_plan_guidance()` appendage.

Any change to the exact text of blocks 4, 12, or 13 requires:

1. Update to this contracts file.
2. Update to corresponding golden tests.
3. Brief note in `brainstorming.md` explaining the motivation.
