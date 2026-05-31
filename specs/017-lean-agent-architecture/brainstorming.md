# Brainstorming: Lean Agent Architecture

**Branch**: `017-lean-agent-architecture` | **Date**: 2026-03-18

> This document preserves the exploratory thinking, iteration history, first-principles analysis, inversion analysis, second-order consequences, and rejected alternatives that informed the final specification. The final spec captures the WHAT; this file captures the WHY behind design evolution so future contributors inherit the context, not just the conclusion.

## Table of Contents

1. [Problem Framing](#1-problem-framing)
2. [Iteration History](#2-iteration-history)
3. [First-Principles Analysis](#3-first-principles-analysis)
4. [Inversion Analysis](#4-inversion-analysis)
5. [Second-Order Consequences](#5-second-order-consequences)
6. [The Hardcoding Trade-Off](#6-the-hardcoding-trade-off)
7. [Rejected Alternatives](#7-rejected-alternatives)
8. [Open Questions Parked for Future Work](#8-open-questions-parked-for-future-work)

---

## 1. Problem Framing

### What triggered this work

Three signals converged:

1. **User-reported slowness**: Substantive queries taking 12-18s end-to-end; users complaining in Slack.
2. **CTO architectural feedback** (Christian): Flagged that the multi-node pipeline was over-engineered and biased toward retrieval on creative tasks.
3. **Industry reference prompts** (Anthropic, Cursor, Bolt, OpenAI) consistently use a single-loop architecture with no pre-agent gate, no separate planner, no separate verifier.

### The observation

Our graph: `conversational_gate → agent → planner → tools → reflect → (verify × retries) → generate → finalize`.

Per tool-using query:

- gate: 1 Haiku call (~0.5-1s)
- planner: 1 Sonnet call (~1.5-3s)
- agent: 1-3 Sonnet calls (tool loop)
- verify: 0-3 Sonnet calls (retry loop; ~1-2s each)
- generate: 1 Sonnet call (~2-4s)
- finalize: 1 Sonnet/Haiku call (~0.5-1s)

Total: 5-10 LLM calls for one answer. Industry norm is 1-3.

### The guiding question

Can we collapse this to `agent ⇄ tools/reflect → finalize` without losing quality? If so, at what cost to the edges (greetings, creative tasks, clarifications)?

---

## 2. Iteration History

### Iteration 1 — "Remove everything except the agent"

**Idea**: Single agent node; delete gate, planner, verify, finalize, direct_response. Let the agent loop handle all routing decisions.

**Problem surfaced**:

- Greetings go through heavy Sonnet; +2-3s regression on 10-20% of traffic.
- Tools-disabled mode loses its fast path.
- `confidence` and `grounding` fields — relied on by downstream — have nowhere to come from.
- `finalize` does legitimate post-processing (metadata, observability, cross-session memory updates from Spec 016) that doesn't need an LLM but still needs to run.

**Verdict**: Too aggressive. Breaks downstream contracts and regresses non-substantive paths.

### Iteration 2 — "Keep gate as fast pre-filter, downgrade verify to Haiku + conditional, make finalize deterministic"

**Idea**:

- Keep gate but add a regex+length pre-filter so only ambiguous messages hit the LLM.
- Keep verify but switch to Haiku and skip when agent confidence is high.
- Make finalize deterministic — parse metadata from agent output.

**Problem surfaced**:

- The pre-filter regex (`^(hi|hello|thanks)[!.?]*$`) is hardcoded. User principle violated: "no hardcoded stuffs".
- Conditional verify requires a "confidence" signal; the only way to get it is from... the verify call. Circular.
- Keeping verify means keeping the same-context self-critique pattern, which research caution applies to.

**Verdict**: Hardcoded rules violate user principle. Verify downgrade doesn't fix the fundamental pattern problem.

### Iteration 3 — "Pure ReAct, minimal hardcoding"

**Idea**: Remove gate, planner, verify entirely. Use the agent's native ReAct loop. Iterative refinement (agent revises after seeing new tool results) replaces verify's role. Consolidated prompt with named blocks replaces gate's role. Finalize becomes deterministic with agent self-declared metadata.

**Why this holds up**:

- The research caution about self-critique applies to single-shot same-context critique; iterative refinement is a different pattern (agent sees NEW info: tool results).
- Consolidated prompt blocks are easier to reason about, test, and version-control than node-level logic.
- Agent self-declared confidence via metadata tag is more informed than a separate finalize LLM (agent has just produced the answer; it has full context).
- Mirrors leaked production patterns from Anthropic, Cursor, Bolt, OpenAI.

**Concern raised**: Does removing the gate break context-dependent short messages like "yes" and "tell me more"? → Addressed by adding `<conversational_grounding>` prompt block.

**Verdict**: Adopted as the working approach.

### Iteration 4 — Downstream validation

**Idea**: Before finalizing, systematically validate iteration 3 against every query type the system sees in production.

**Matrix built**: 20 query shapes × handling in new architecture. Results:

- 14 rows: identical or better handling.
- 4 rows need new golden tests: short-message continuation, creative/generative, no-data honest response, summarize-prior-conversation.
- 2 rows need explicit prompt coverage: greeting+question mix, user corrections mid-thread.

**Problem surfaced**: Streaming filter for `<agent_metadata>` tag needs partial-tag buffering or users will see raw XML mid-stream.

**Verdict**: Added `<conversational_grounding>` block, 4 new goldens, and partial-tag buffering spec. This became the final specification.

### Why we're not calling it "v4"

Version suffixes in spec files accumulate cruft. The final specification is the specification. This brainstorming file preserves the evolution for anyone who wants to understand how we got here.

---

## 3. First-Principles Analysis

### What is an agent actually required to do?

Decompose to primitives:

1. **Understand the user's intent** — what do they want?
2. **Decide whether external information is needed** — or can the model answer from its own knowledge?
3. **If external, decide which tools to use and in what order** — planning.
4. **Invoke tools and observe results** — action.
5. **Decide whether results are sufficient or more tools are needed** — reflection.
6. **Synthesize a final answer grounded in observed results** — generation.
7. **Optionally check the answer before emitting** — review.
8. **Package the answer with metadata for downstream consumers** — finalize.

### Where do current nodes map?

| Primitive | Current Node | Required as Separate LLM Call? |
|-----------|--------------|--------------------------------|
| 1. Understand intent | gate + agent (duplicated) | No — the agent must do this anyway |
| 2. Decide external info needed | gate + agent (duplicated) | No — prompt guidance suffices |
| 3. Plan tools | planner + agent (serialized round-trip) | No — Sonnet 4.6 thinks natively |
| 4. Invoke | tools (deterministic) | N/A — no LLM |
| 5. Reflect | reflect (deterministic summary) + agent loop | No — the agent's next step IS reflection |
| 6. Synthesize | generate | Yes — ONE call |
| 7. Review | verify | Only if different context is available; otherwise inline prompt instruction |
| 8. Finalize | finalize LLM | No — metadata is derivable or agent-declared |

**Conclusion**: Steps 1, 2, 3, 5, 7, 8 don't require dedicated LLM calls. Only steps 4 (tool invocation, deterministic) and 6 (generation) are truly separate. Collapsing 1, 2, 3, 5, 6, 7 into one agent loop matches the primitive decomposition.

### What makes tool calls different from reasoning steps?

- Tool calls are external side-effects with observable results that bring new information into context.
- Reasoning steps are internal; the model doesn't get new information.
- This is why **iterative refinement after tool results works** (new info) but **single-shot self-critique doesn't** (no new info).
- It also explains why verify-after-generate is the weakest pattern: verify sees the same information the generator already saw.

---

## 4. Inversion Analysis

### Q: If we wanted to *maximize* latency, what would we do?

- Add more LLM nodes between user and answer.
- Use the largest model for every step, including trivial ones.
- Force every query through every node regardless of intent.
- Add retry loops with small backoff.
- Duplicate intent classification at each node.
- Serialize structured output that the next node parses back to text.

**Mirror**: Current architecture has most of these. ✓

### Q: If we wanted to *maximize* quality, what would we do?

- Give the synthesizing model full context: conversation, tools, tool results, user preferences, thinking budget.
- Allow the model to iterate: call tools, see results, revise plan, call more tools.
- Ask the model to review its answer before emitting, not after.
- Give the model explicit guidance on when to use tools vs not.
- Preserve persona, preferences, and conversation state across turns.
- Trust the model's self-assessment more than a peer model's after-the-fact judgment.

**Mirror**: Proposed architecture aligns with all of these. ✓

### Q: What does "good" look like if we succeed?

- Single Sonnet call handles 90%+ of queries end-to-end.
- Agent's tool selection matches human gold-label 95%+ of the time.
- Confidence/grounding fields are present on 95%+ of final answers.
- P95 end-to-end latency is within 6-8s for tool queries (down from 12-18s).
- Hallucination rate equal or better on evaluation suite.
- Greeting latency regresses but stays under 4s (acceptable for <10% of traffic).

### Q: What does failure look like?

- Agent forgets to emit `<agent_metadata>` tag — finalize loses confidence signal.
- Short-message continuation regresses — "yes to what?" responses.
- Creative tasks still get retrieval contamination because `<tool_policy>` didn't clearly guide "no tools for creative".
- Partial tag leaks to frontend as visible XML.
- Hallucination rate increases because iterative refinement didn't catch an ungrounded claim.

**Mitigations planned for each**: observability counter, dedicated goldens, prompt reinforcement, partial-tag buffering, hand-review batch + Phoenix gating.

---

## 5. Second-Order Consequences

### What changes that we're not directly targeting?

**Phoenix traces become simpler**: Fewer spans per query. Easier debugging. Side benefit.

**Prompt engineering surface area grows**: More responsibility on the consolidated system prompt. Need to invest in prompt test coverage.

**LLM provider lock-in softens**: Fewer provider-specific features used (no parallel tool call + structured output + thinking budget all at once). Ironically easier to swap providers.

**Cross-session memory injection (Spec 016) becomes simpler**: Only one system prompt to inject into, not three.

**Debugging regressions becomes harder in one way**: When the single agent loop misbehaves, harder to isolate whether it's tool selection, review, or output formatting. Mitigation: dedicated golden tests for each prompt block.

**Cost drops significantly**: 60-80% reduction in per-query LLM spend (4-5 Sonnet calls → 1 Sonnet call). Side benefit.

**Observability tooling for per-phase metrics stays useful**: We still have metrics per node (agent, tools, reflect, finalize) because they're separate LangGraph nodes. Just fewer of them.

### What could regress that we're not obviously targeting?

**Structured planning trace**: The planner emitted a structured `QueryExecutionPlan` some ops tooling may consume. We need to check if anything downstream reads it.

**Verify retry count metric**: If any dashboard uses `verify_retry_count`, it disappears. Low risk — checked; no external consumers.

**Intent distribution dashboard**: Based on gate's classification. Need to derive from agent's `intent_label` in metadata tag instead.

### What emergent behaviors might appear?

**Agent may over-call tools**: If `<tool_policy>` is less firm than the gate's hard decision, agent might retrieve on tasks where it shouldn't. Mitigation: explicit creative/no-tool guidance in `<tool_policy>`.

**Agent may under-review claims**: Without a separate verify step enforcing review, `<final_answer_review>` in the prompt might be skipped under time pressure. Mitigation: explicit check-each-claim instruction; measure via evaluation suite.

**Metadata tag becomes a de facto agent API**: Downstream consumers may start wanting more fields. Mitigation: tag schema is versioned in `contracts/metadata-tag.md`.

---

## 6. The Hardcoding Trade-Off

User directive: "we dont want too hardcoded stuffs".

### What counts as "hardcoded"?

- Regex that matches specific phrases (e.g., `^(hi|hello)$` → force greeting path).
- If/elif chains on message content in Python.
- Static tool ordering rules in code.
- Hardcoded thresholds (e.g., "if tool_rounds > 2, force verify").

### What does NOT count as "hardcoded"?

- Prompt guidance written in natural language that the LLM interprets flexibly.
- Deterministic logic for OBSERVED state (e.g., `if tools == []: route to direct_response`).
- Regex for parsing a well-defined machine-emitted tag (`<agent_metadata>`).
- Schema validation (Pydantic).
- Feature flags.

### Why this distinction matters

Hardcoded content rules are brittle: "hi there, what's the NL rate?" fails a greeting regex but is clearly greeting+question. "can you help me" could be conversation or clarification depending on prior turn. Rules written in Python miss the flexibility LLMs have.

Prompt guidance gives the LLM the principle and lets it apply judgment. "Short messages are continuations when prior turn asked a question — otherwise greetings" is a principle, not a rule. The LLM applies it to novel phrasings.

### Where we still have necessary determinism

- Routing on `tools == []` (observable state, not content).
- Parsing `<agent_metadata>` tag (the agent emits it in a fixed schema; we just parse).
- SSE filter stripping the tag (user-facing correctness demands it).

These are fine — they're deterministic because they should be, not because we're afraid to trust the LLM.

---

## 7. Rejected Alternatives

### RA1: Keep gate as a deterministic pre-filter (regex + length)

**Why rejected**: Hardcoded rules fail on edge cases (greeting+question mix, polite prefixes). User principle violation.

### RA2: Downgrade verify to Haiku instead of removing

**Why rejected**: Saves latency but preserves the flawed pattern (same-context self-critique). Iterative refinement is strictly better.

### RA3: Make verify conditional on agent confidence

**Why rejected**: Chicken-and-egg — the only way to get confidence is from verify-like logic. The agent self-declaration approach gets confidence for free.

### RA4: Add a `<self_critique>` tool the agent can invoke on demand

**Why rejected for v1, parked for future**: Elegant but adds a tool and complicates the tool registry. Not needed if `<final_answer_review>` prompt block works. Revisit if emission rate or hallucination rate disappoint.

### RA5: Subagent per paradigm (NL-to-SQL subagent, NL-to-Cypher subagent)

**Why rejected for v1, parked for future**: The main agent with good tool descriptions handles paradigm selection well. Subagents add graph complexity. Revisit if a specific paradigm's accuracy plateaus.

### RA6: Speculative parallel tool prefetching (kick off likely tools while agent thinks)

**Why rejected for v1**: Complex coordination; cost optimization only when tool calls are cheap. Most of our tool calls hit knowledge base which has its own latency.

### RA7: Use structured output (Instructor/tool call) for metadata instead of XML tag

**Why rejected for v1**: Streaming compatibility is worse for structured output in the final message. XML tag streams naturally and is easy to filter. Plan B if XML emission rate drops.

### RA8: Keep all five nodes but parallelize where possible

**Why rejected**: Parallelism here is constrained by logical dependencies (gate → agent → planner → agent). Can't parallelize a dependency chain.

### RA9: Adaptive reasoning effort (start at `low`, escalate on retry)

**Why rejected for v1, parked for future**: Would require a proxy node to detect "should escalate" state. Orthogonal to this refactor. Can be added later.

### RA10: Remove `direct_response` entirely, route tools-disabled through agent

**Why rejected**: Tools-disabled users get +3-4s latency for no benefit. The routing decision for this path is deterministic (observable state), so keeping the fast path is free correctness.

---

## 8. Open Questions Parked for Future Work

### Q1: Should the agent have access to a `self_critique` tool for high-stakes queries?

Deferred. Measure hallucination rate post-Phase 2; revisit if it regresses on complex multi-step queries.

### Q2: Should we introduce subagents for specific paradigms?

Deferred. Measure tool-selection accuracy by paradigm post-Phase 1; revisit if any paradigm underperforms.

### Q3: Should reasoning effort be adaptive?

Deferred. Flat "high" for now; measure if simple queries waste budget post-refactor.

### Q4: Should the agent self-summarize tool results mid-loop to manage context?

Partially addressed by Spec 015 (state distillation). Revisit if long tool chains exceed context.

### Q5: Should confidence/grounding be calibrated against evaluation judgments?

Future work. Calibration requires a large labeled dataset; nice-to-have, not blocking.

### Q6: Should we expose the agent's reasoning trace to Phoenix for debugging?

Currently Phoenix auto-captures thinking when extended thinking is enabled. Verify this still works after refactor; if not, add explicit span.

### Q7: Should hybrid creative-plus-retrieval queries get a structured planning prompt?

Example: "Draft an intro email to our top Java developer in Amsterdam." The agent must retrieve first (who is the top Java developer), then generate (draft the email). Current guidance in `<tool_policy>` handles this correctly (the agent recognizes the retrieval dependency), but there is no golden regression test today. **Decision**: add `hybrid_creative_plus_retrieval` golden row in T061 so the behavior is pinned. Revisit only if the golden fails reproducibly.

### Q8: Should common-knowledge questions ever trigger a tool call as a sanity check?

Example: "What's a REST API?" The model's training knowledge is authoritative. Calling a tool would add 2-4s latency and risks retrieving internal docs that conflict with the canonical public definition. **Decision**: explicitly in-scope as "no tools" per `<tool_policy>` ("When the user is asking about general knowledge covered by your training"). Golden row `common_knowledge_no_tools` enforces it.

### Q9: Should self-reference queries re-invoke tools to retrieve prior context?

Example: "What did you just tell me?" The conversation history already contains the answer. Re-invoking tools would be wasteful and risks retrieving different documents. **Decision**: explicitly in-scope as "no tools" via `<conversational_grounding>` + history. Golden row `self_reference_no_tools` enforces it.

### Q10: Should partial-data queries trigger a verify-like loop to estimate completeness?

Example: user asks for "developers in NL and DE", only NL data is returned. The agent must (a) answer for NL, (b) acknowledge no DE data, (c) not fabricate DE candidates. `<final_answer_review>` covers this ("Is every factual claim traceable to tool output or common knowledge?"). **Decision**: no separate loop; enforce via prompt + `partial_data_honest_gap` golden row.

### Q11: Should multi-turn refinement re-use prior tool results from state?

Example: turn 1 retrieves all developers in EU; turn 2 asks "just for NL". The agent could filter the prior result set without a new tool call. However, the tool result may have been truncated, and filter correctness depends on tool-specific semantics. **Decision (v1)**: re-run the tool with the refined parameter — simpler, correct, bounded extra latency. **Future**: measure duplicate-retrieval rate post-launch; if high, add a `<cached_tool_results>` prompt block referencing state. Golden row `refinement_reruns_tool` pins the v1 behavior.

---

## Credits

- CTO Christian — original architectural observation and creative-task contamination report.
- Kamil Sojka — prompted the parallel-fanout refactor (PR #21794) that fed into `<parallel_tool_calling>`.
- Tetiana — surfaced the clarification-flow bug (PR #21800) that shaped `<ambiguity_handling>` and `request_clarification` tool wiring.
- Anthropic, Cursor, Bolt, OpenAI system prompt leaks for the reference pattern.
- Shinn et al. (Reflexion) and Yao et al. (ReAct) for the theoretical grounding of iterative refinement.
