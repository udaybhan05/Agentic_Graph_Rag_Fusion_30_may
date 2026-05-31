# Research: Lean Agent Architecture

**Branch**: `017-lean-agent-architecture` | **Date**: 2026-03-18

## R1: Remove Planner Node vs Keep It

**Decision**: Remove the dedicated `planner` LLM call. Let Sonnet 4.6's native extended thinking (reasoning) drive tool selection and sequencing from within the single agent call.

**Rationale**:

- Anthropic's Claude Sonnet 4.6 release notes (2026) explicitly feature agent planning as a headline capability. The model natively decomposes complex queries and selects tools without an external planner. The dedicated planner call duplicates what the model now does internally.
- Industry leaks from Anthropic, Cursor, Bolt, and OpenAI coding agents consistently show a single-loop architecture with NO pre-agent planning LLM. They rely on the main agent's reasoning to plan, act, reflect, and revise in one loop.
- The planner currently produces a structured `QueryExecutionPlan` that is converted back to text and injected into the agent prompt — the agent re-interprets it. Net: round-trip serialization adds 1.5-3s latency with no quality gain.
- Removing the planner eliminates drift between planner-predicted tools and agent-actual tools (a source of confusion in Phoenix traces).

**Alternatives considered**:

- **Keep planner but downgrade to Haiku**: Saves cost but retains the round-trip latency. Rejected — still slower than extended thinking.
- **Keep planner, run in parallel with agent's first reasoning step**: Complex orchestration, unclear quality win. Rejected as premature optimization.
- **Subagent pattern (dedicated NL-to-SQL subagent for complex paradigms)**: Deferred to future work. The current planner covers a broader scope than subagents would and most queries don't need it.

**References**:

- Anthropic Claude Sonnet 4.6 release notes, Jan 2026.
- Leaked Cursor system prompt (Dec 2025) — single-agent loop with tool use.
- Leaked Bolt.new system prompt (Nov 2025) — no planner; extended reasoning handles planning.
- Phoenix traces on `langgraph-retrieval-agents` production, Mar 2026 — planner→agent tool mismatch observed in 8% of tool queries.

## R2: Remove Verify Node vs Downgrade to Haiku

**Decision**: Remove the `verify` LLM node entirely. Replace with (a) iterative refinement in the ReAct loop and (b) an explicit `<final_answer_review>` prompt block instructing the agent to check each claim against evidence before emitting the final answer.

**Rationale**:

- The canonical concern about removing `verify` cites research on "single-shot self-critique" (e.g., TechRxiv 2026 "Limits of Self-Correction in LLMs"). This research is about asking the same model "was your answer right?" in the same context — the model is blind to the same information it was blind to the first time.
- **Iterative refinement is not single-shot self-critique**. In the ReAct loop, the agent sees NEW information between rounds — tool results. The agent is not asked "was your answer right?" but rather "given these new tool results, should you revise your plan?" This is the pattern Anthropic, OpenAI, and Cursor production agents rely on — it works.
- The `verify` node as implemented runs AFTER the agent has committed to its answer and operates on the same context the agent already saw. This is the weak pattern. Iterative refinement (revise-during-loop) is the strong pattern.
- Adding an explicit `<final_answer_review>` prompt block asks the agent to do a claim-by-claim evidence check BEFORE emitting the final answer — with the option to call more tools (iterative refinement) or explicitly qualify claims ("Based on partial evidence..."). This captures the verify node's intent without its latency or its same-context blindness.
- Phoenix data on our production shows `verify` retry rate is <3%; the signal is weak, and the ~2s latency cost is high.

**Alternatives considered**:

- **Downgrade verify to Haiku**: Halves the latency but preserves the flawed pattern (same-context self-critique). Rejected.
- **Make verify conditional (only when agent confidence is low)**: Requires a confidence signal that doesn't exist without a verify-like call; circular. Rejected.
- **Keep verify but run in parallel with generate**: Doesn't reduce latency (still bounded by the slower call) and increases complexity. Rejected.
- **Add `<self_critique>` tool the agent can call when uncertain**: Future work — not needed for v1 per the current baseline evaluation.

**References**:

- "Limits of Self-Correction in LLMs: A Formal Analysis" (TechRxiv 2026) — single-shot critique fails on correlated error modes.
- "Reflexion: Language Agents with Verbal Reinforcement Learning" (Shinn et al., NeurIPS 2023) — iterative refinement with new information works.
- "ReAct: Synergizing Reasoning and Acting in Language Models" (Yao et al., ICLR 2023) — the pattern this refactor exploits.
- Internal Phoenix dashboard, Mar 2026 — verify retry rate, hallucination rate by presence of retry.

## R3: Remove Conversational Gate vs Keep as Fast Pre-Filter

**Decision**: Remove the `conversational_gate` node. Absorb intent classification into the agent's `<tool_policy>` and `<conversational_grounding>` prompt blocks.

**Rationale**:

- The gate's most critical job is disambiguating short context-dependent messages ("yes", "tell me more") using 3 turns of conversation history. This is a prompt-engineering problem, not an architectural problem. A dedicated `<conversational_grounding>` prompt block can enumerate the patterns explicitly (continuation, polite ack, pure greeting, correction, clarification answer).
- Removing the gate saves 0.5-1s on every query. Even if we accept +1-2s latency on the greeting path (Sonnet vs Haiku), greetings are <10% of traffic per production logs. Net latency improvement is positive.
- The gate currently misroutes creative/generative tasks (Christian's reported bug: "help me create a persona" goes to `substantive → agent + tools` and the "when in doubt, search" prompt contaminates the response with KB search results). Consolidated prompt fixes this directly.
- Industry reference (Cursor, Claude Code, Bolt) — none of these use a pre-agent gate. The main agent decides whether to use tools.

**Alternatives considered**:

- **Keep gate with deterministic pre-filter (regex + length heuristics)**: Introduces hardcoded rules that break on edge cases ("hi there, what's the rate in NL?" — greeting + question mix). Rejected per user's "no hardcoded stuff" principle.
- **Keep gate but expand to 3-way (conversational, substantive, generative)**: Still a pre-agent LLM call; just more taxonomy. Doesn't save latency. Rejected.
- **Move gate decision into agent's first message via forced tool call**: Architecturally messy; LangGraph would need to inspect tool call to route. Rejected.

**Risk accepted**: Greeting-path latency regresses +1-2s because Sonnet > Haiku on pure greetings. Mitigated by (a) greetings being <10% of traffic, (b) the +2s budget in SC-005, (c) rollback flag if observed regression exceeds budget.

**References**:

- Production logs `langgraph-retrieval-agents` Mar 2026 — greeting traffic percentage.
- Leaked Cursor system prompt — intent classification inline in main prompt.
- PR #21800 (LRA) — `<ambiguity_handling>` block already covers clarification; extending to continuation is natural.

## R4: Keep direct_response for Tools-Disabled Mode

**Decision**: Keep `direct_response` node but route to it ONLY when the user explicitly disables all tools (`tools == []` in request).

**Rationale**:

- When users disable tools via the frontend toggle, they've declared they don't want retrieval. Routing them through the heavy agent just to have it decide "no tools" wastes latency.
- Haiku-speed direct response (~2-3s) is a meaningful UX improvement over Sonnet agent path (~5-7s) for this minority but valid mode.
- Keeping this path does NOT reintroduce the gate's problems — the decision is deterministic (tools == []), not probabilistic (is-this-a-greeting).
- Removing `direct_response` entirely was considered but would degrade the tools-disabled mode without a compensating benefit.

**Alternatives considered**:

- **Remove direct_response; route everything through agent**: Rejected — adds 2-4s latency to the tools-disabled chat mode.
- **Route greetings to direct_response too (like the old gate did)**: Rejected — this reintroduces the classification problem in code instead of prompts.

## R5: Deterministic Finalize via Agent Self-Declared Metadata

**Decision**: The agent appends an `<agent_metadata>` XML tag to its final answer containing `<confidence>`, `<grounding>`, and `<reasoning>` fields. `finalize` parses this tag deterministically. The tag is stripped from user-visible SSE output.

**Rationale**:

- `confidence` and `grounding` are the only `finalize` fields that benefited from an LLM call in the old architecture. Everything else (`tool_rounds`, `source_count`, `errors`, `tokens_used`, `latency_ms`, `intent_label`) is derivable from observable state.
- Having the agent self-declare these means the answering model has full context (it just produced the answer), which is strictly more informed than a separate finalize LLM that only sees the final message.
- XML-like tag format (vs JSON) is more robust to streaming — easier to detect partial tags; Anthropic models reliably emit well-formed XML per docs and our traces.
- Parsing with regex in `finalize` is O(ms); no network call; no retry logic needed.
- Fallback is honest: if tag is missing, record `confidence="unknown"` and `grounding="not_applicable"`; track emission rate via Prometheus counter; surface to Phoenix as missing tag event.

**Alternatives considered**:

- **Keep finalize LLM call but downgrade to Haiku**: Adds 0.3-0.5s; less informed than agent self-declaration (Haiku sees only final text, not tool results). Rejected.
- **Derive confidence from `tool_rounds` + `source_count` heuristically**: Hardcoded formula is brittle; better to ask the model. Rejected.
- **Structured output via Instructor/tool call**: More complex integration; tag-in-answer is simpler and works naturally with streaming. Kept in mind as Plan B if emission rate drops.

## R6: Streaming Filter for Agent Metadata Tag

**Decision**: Add a regex-based filter in `copilot.py` SSE emitter that strips `<agent_metadata>...</agent_metadata>` from `TEXT_MESSAGE_CONTENT` events and `StateSnapshotEvent` content before forwarding to the frontend.

**Rationale**:

- Users must never see raw XML in their rendered chat. The tag is for backend consumption only.
- SSE chunks arrive as small token deltas. A naive regex on each chunk would fail when the tag is split across chunks. Solution: buffer up to ~500 chars at stream tail; release buffered content when either (a) tag is closed or (b) buffer limit reached.
- Final `StateSnapshotEvent` containing the full message also needs filtering — same regex applies.
- Fail-open policy: if the filter can't fully parse the tag (malformed), emit literal content and log a metric. Prevents the filter from becoming a single point of failure.

**Alternatives considered**:

- **Have the agent put metadata in a separate non-streaming tool call**: Adds complexity; loses the benefit of in-context self-assessment. Rejected.
- **Stream everything and strip client-side**: Leaks raw XML to the UI for a few frames; user-visible. Rejected.
- **Use a sentinel character sequence instead of XML tag**: Less robust to legitimate user content collision; XML has well-understood parsing semantics. Rejected.

## R7: Consolidated Prompt Strategy

**Decision**: Consolidate all behavior previously handled by gate, planner, verify into the single agent system prompt via distinct named blocks: `<tool_policy>`, `<parallel_tool_calling>`, `<conversational_grounding>`, `<ambiguity_handling>`, `<data_trust_hierarchy>`, `<retrieval_thinking_frameworks>`, `<reflection_checkpoints>`, `<final_answer_review>`, `<final_answer_format>`.

**Rationale**:

- Named blocks are easier to read, review, and test in isolation than monolithic prompts.
- Prompt caching (Spec 013) caches the entire static prefix — growing the prompt doesn't grow per-call cost.
- Each block addresses one concern: `<tool_policy>` (when/how to use tools), `<parallel_tool_calling>` (fanout principles — preserved verbatim from PR #21794), `<conversational_grounding>` (short-message disambiguation — replaces gate), `<ambiguity_handling>` (clarification — preserved from PR #21800), `<final_answer_review>` (pre-emission claim check — replaces verify), `<final_answer_format>` (metadata tag schema).
- Block ordering matters: policy and grounding rules come before task-specific guidance; review and format come at the end so they're fresh in the model's context when it emits.

**Alternatives considered**:

- **One big unstructured system prompt**: Harder to maintain; harder to diff; harder to unit-test individual blocks. Rejected.
- **Split across multiple system messages**: LiteLLM normalizes them anyway; structural complexity without benefit. Rejected.
- **Use LangChain's prompt templating with separate template files**: Overengineered for this scope. Rejected.

## R8: Industry Patterns — Leaked System Prompts Analysis

**Decision**: The target architecture mirrors patterns observed in leaked agent systems from Anthropic (Claude Code), Cursor, Bolt, and OpenAI coding agents.

**Key findings from leaks** (Dec 2025 - Feb 2026):

| System | Architecture | Planner | Verify/Critique | Intent Gate |
|--------|--------------|---------|-----------------|-------------|
| Claude Code | Single agent loop, tool-use | Inline (thinking) | Inline (review before edit/commit) | None |
| Cursor | Single agent loop | Inline (thinking) | Inline (pre-commit self-check) | None |
| Bolt.new | Single agent loop | Inline | Inline | None |
| OpenAI Operator | Single agent loop | Inline | Inline | None (query-type router at API level, not LLM) |
| Claude Agent SDK reference | Single loop with extended tool use | Inline | Inline prompt instructions | None |

**Pattern observations**:

- All systems use a single main agent loop; none have a pre-agent gate, a separate planner LLM, or a post-agent verify LLM.
- All rely on explicit prompt guidance for self-review ("before you respond, check X") rather than a separate LLM call.
- All use prompt caching to keep the large consolidated system prompt cheap.
- Intent classification, when present, is a fast deterministic layer (e.g., "is this a code query?" router) OR absorbed into the main prompt.
- Tool-use decisions are made by the main agent based on prompt guidance describing each tool's purpose.

**Rationale for adoption**:

- These systems are proven at scale with known latency + quality trade-offs. Copying this pattern is lower-risk than inventing something new.
- Our current 5-node architecture is an outlier. The refactor brings us in line with industry practice.

**References**:

- Claude Code system prompt leak, Anthropic community, Jan 2026.
- Cursor system prompt leak, Dec 2025.
- Bolt.new system prompt leak, Nov 2025.
- OpenAI Operator reverse-engineered prompts, Feb 2026.
- Claude Agent SDK documentation, Anthropic, Mar 2026.
