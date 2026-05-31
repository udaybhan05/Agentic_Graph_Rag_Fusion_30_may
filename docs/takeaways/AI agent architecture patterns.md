# AI Agent Architecture Patterns: Industry Research Report

---

## 1. Anthropic — Claude Code (Leaked March 2026)

**Source:** Claude Code v2.1.88 source leak (March 2026), Anthropic's official "Building Effective Agents" guide, and "How we built our multi-agent research system" engineering blog post.

**URLs:**

- https://www.anthropic.com/engineering/built-multi-agent-research-system
- https://www.anthropic.com/research/building-effective-agents
- https://code.claude.com/docs/en/agent-sdk/agent-loop
- https://www.varonis.com/blog/claude-code-leak
- https://www.mindstudio.ai/blog/claude-code-source-leak-three-layer-memory-architecture/

### Architecture: Single Agent Loop with On-Demand Sub-Agent Spawning

Claude Code uses a single monolithic agent loop (the **QueryEngine**) — NOT a multi-node graph. The core pattern is:

1. **Receive prompt** → assemble system prompt (identity + tool instructions + CLAUDE.md + environment context)
2. **Query loop** → stream to Anthropic API → handle tool-use blocks → feed results back → repeat
3. **Return result** when Claude produces a response with no tool calls

**LLM calls per user query:** Variable. A simple question = 1-2 turns. Complex refactor = dozens of turns. Each "turn" is one LLM API call.

**Reflection/Verification:** There is **NO separate reflection node**. Reflection is purely inline — the model's own reasoning within each turn determines whether more tool calls are needed. The system relies on:

- **Extended thinking** (`<thinking>` blocks) as an inline scratchpad for planning
- **Interleaved thinking** after tool results to evaluate quality and decide next steps
- **Error feedback** — tool failures return as `tool_result` blocks, allowing the model to reason about failures and try alternatives

**Sub-agents (Task tool):** For complex work, the main agent can spawn sub-agents via a Task tool. Each sub-agent:

- Gets a fresh context window (no parent history)
- Has a restricted or specialized tool set
- Returns only its final summary to the parent (not the full transcript)
- This is the key context management strategy — avoids context bloat

**Key Latency Techniques:**

- **Parallel tool execution** — read-only tools (Read, Glob, Grep) run concurrently; state-modifying tools (Edit, Write, Bash) run sequentially
- **Automatic compaction** — when context approaches the limit, older history is summarized (preserving key decisions and recent exchanges)
- **Effort levels** — low/medium/high/max — letting you trade reasoning depth for speed
- **Prompt caching** — system prompt, tool definitions, and CLAUDE.md are cached across turns, reducing cost and latency for repeated prefixes

### Anthropic's Multi-Agent Research System (Production)

For Claude Research (the web research feature), Anthropic uses a different pattern — **orchestrator-worker**:

- A **lead agent** (Claude Opus 4) plans the research, spawns 3-5+ subagents (Claude Sonnet 4) in parallel
- Each **subagent** independently searches, evaluates, and returns compressed findings
- A **CitationAgent** post-processes for proper attribution
- **15x more tokens** than standard chat interactions
- Token usage explains **80% of performance variance** — more tokens = better results
- Multi-agent Opus 4 lead + Sonnet 4 subagents outperformed single-agent Opus 4 by **90.2%** on their internal research eval

**Scaling rules embedded in prompts:**

- **Simple fact-finding:** 1 agent, 3-10 tool calls
- **Direct comparisons:** 2-4 subagents, 10-15 calls each
- **Complex research:** 10+ subagents with divided responsibilities

### Internal vs External System Prompts

The leak confirmed Anthropic uses two distinct system prompt sets controlled by a compile-time `process.env.USER_TYPE === 'ant'` flag:

- **External prompt:** "Lead with the answer or action, not the reasoning" — optimized for brevity
- **Internal prompt:** "Before your first tool call, briefly state what you're about to do" — prioritizes detailed reasoning and verification

> **Trade-off chosen:** Quality via more tokens rather than more nodes. The single-loop architecture keeps latency low while the model's own reasoning handles verification inline. Sub-agents are used only when context management demands it, not for separate verification steps.

---

## 2. Bolt.new / StackBlitz

**Source:** Leaked system prompt (October 2024), open-source bolt.diy repository, community analysis.

**URLs:**

- https://github.com/jujumilk3/leaked-system-prompts/blob/main/bolt.new_20241009.md
- https://github.com/stackblitz-labs/bolt.diy
- https://github.com/stackblitz/bolt.new

### Architecture: Single Agent Loop with In-Browser Execution

Bolt.new is architecturally simple compared to other systems:

- **Single LLM call** per user interaction (no multi-agent orchestration)
- The model has complete control over an in-browser **WebContainer** (Node.js runtime)
- The model plans, writes code, and observes results within a single conversation loop

**LLM calls per user query:** Typically 1 (generation), with follow-up calls only when the user provides feedback or the model iterates on errors.

**Reflection/Verification:** None built-in. The model generates code in one pass. Verification happens through:

- The browser executing the code immediately (runtime errors surface naturally)
- The user observing the result and providing feedback
- No separate verifier, no reflection loop, no structured self-correction

**Key Latency Technique:** The entire environment (filesystem, package manager, terminal, browser) runs in-browser via **WebContainers**, eliminating server round-trips for execution. The model gets immediate feedback from code execution without network latency.

**System Prompt Structure:**

- **Identity:** "You are Bolt, an expert AI assistant and senior software developer"
- Explicit environment constraints (no native binaries, no pip, limited shell)
- Strict formatting rules (2-space indentation, specific HTML elements)
- Code formatting via `<boltArtifact>` XML tags with file actions

> **Trade-off chosen:** Maximum speed via single-pass generation, sacrificing self-correction quality. The bet is that WebContainer's instant execution feedback + user iteration is faster than agent self-correction loops.

---

## 3. OpenAI — Agents SDK & Deep Research

**Source:** Official SDK documentation, Agents SDK blog posts, Deep Research technical breakdown.

**URLs:**

- https://developers.openai.com/api/docs/guides/agents
- https://openai.com/index/the-next-evolution-of-the-agents-sdk/
- https://openai.com/index/introducing-deep-research/
- https://blog.promptlayer.com/how-deep-research-works/
- https://tianpan.co/blog/2026-04-12-deep-research-agents-orchestrating-multi-step-search-that-converges

### Agents SDK: Runner-Based Agent Loop

The OpenAI Agents SDK provides a code-first orchestration harness with these primitives:

- **Agent** — defined entity with instructions, tools, and optional structured output
- **Runner** — execution engine managing the agent loop (input → reasoning → tool invocation → state update)
- **Handoffs** — transfer control between agents (routing pattern)
- **Guardrails** — input/output validation that can block or pause execution

**LLM calls per user query:** Variable. Each Runner turn = 1 LLM call. Simple queries = 1-3 calls. Complex multi-agent workflows = many more.

**Reflection/Verification:** No built-in reflection node. Verification is handled through:

- **Guardrails** — pre/post validation logic (not LLM calls, just code checks)
- **Handoffs** — you can create an explicit "verifier agent" but it's opt-in, not default
- **Agents-as-Tools** — hierarchical pattern where an orchestrator calls specialist agents as functions

**Key Design Pattern — "Agents as Tools":**

```
Orchestrator Agent
├── calls SpecialistA as a tool (parallel)
├── calls SpecialistB as a tool (parallel)
└── synthesizes results
```

This is conceptually identical to Claude Code's Task tool pattern.

**Latency Techniques:**

- **Parallel tool calls** — multiple specialist agents run simultaneously
- **Separation of harness from compute** — state can be snapshotted and rehydrated (durable execution)
- **Built-in tracing** for identifying bottlenecks

### OpenAI Deep Research: Plan-Act-Observe Loop

A distinctly different architecture from the Agents SDK:

1. **Clarification** — an intermediate model (gpt-4.1) asks follow-up questions
2. **Prompt rewriting** — original + clarifications synthesized into detailed research prompt
3. **Iterative research** — o3 model decomposes into sub-questions, performs iterative web searches, dynamically pivots
4. **Synthesis** — structured, citation-rich report

**LLM calls per query:** Many. Typically **30-60+ search iterations** over 5-30 minutes. The o3 model maintains hundreds of reasoning steps.

**Stopping criteria (convergence):**

- **Coverage-based:** stops when novel information threshold reached, contradictions resolved, all sub-questions satisfied
- **Budget-driven:** hard limits on wall-clock time (20-30 min), search iterations (30-60), token usage

> **Trade-off chosen:** Extreme quality at high latency and cost. Deep Research is designed for tasks where spending 5-30 minutes and many tokens is acceptable for a comprehensive result.

---

## 4. Cursor / Windsurf / Devin

### Cursor: Agent-First with Plan Mode

**URLs:**

- https://cursor.com/blog/agent-best-practices
- https://gist.github.com/beautyfree/d7367fcc182479fa5c8b323eb9f90a33
- https://www.augmentcode.com/learn/leaked-ai-system-prompts-github

**Architecture:** Single agent loop (ReAct-style) with an optional **Plan Mode**.

**LLM calls per user query:** Variable. Agent mode = multiple turns of tool-call loops. Plan mode adds 1 LLM call for planning before execution begins.

**Reflection/Verification:** Inline, not separate. The agent:

- Uses tools (ReadLints, Bash for tests) to get feedback, then reasons about results
- Has a **reapply** tool — if an `edit_file` fails to produce the expected diff, it retries with a different approach
- No dedicated verifier node

**Plan Mode workflow:**

1. Agent researches codebase via grep and semantic search
2. Generates a structured Markdown plan (saved to `.cursor/plans/`)
3. User reviews/edits the plan
4. Agent executes the plan step-by-step
5. This is a **human-in-the-loop plan-execute pattern**, not an automated plan-execute graph

**Key Latency Techniques:**

- **Background context gathering** — automatically pulls relevant files, cursor position, linter errors, edit history
- **Semantic + grep search** as tools (not separate LLM calls for context retrieval)
- **Agent harness with tools** (not multi-model orchestration)

### Windsurf (Codeium): Cascade Agent

**URLs:**

- https://windsurf.com/
- https://www.latent.space/p/windsurf
- https://simonwillison.net/2025/Feb/25/leaked-windsurf-prompt/

**Architecture:** Single agent loop called **Cascade** with "AI Flow" paradigm.

**LLM calls per user query:** Multiple turns (similar to Cursor/Claude Code pattern).

**Key difference from Cursor:** Windsurf is built as a standalone IDE from the ground up for AI, rather than an extension. This gives deeper control over the development environment.

**Latency Techniques:**

- **Multiple custom and proprietary models** — uses different models for autocomplete (fast, small) vs. multi-step editing (larger model)
- **"Memories" system** for cross-session context persistence
- **MCP integration** for external tool access

### Devin (Cognition Labs): Autonomous Agent-Native IDE

**URLs:**

- https://cognition.ai/blog/devin-2
- https://devin.ai/
- https://devin.ai/agents101

**Architecture:** Fully autonomous **Plan → Execute → Verify** with multi-agent parallelism (Devin 2.0).

**LLM calls per query:** Potentially **hundreds**. Devin is designed for long-running tasks (hours, not seconds).

**Reflection/Verification:** Built-in self-correction loop:

- Monitors CI results, type checkers, linters
- Fixes its own errors iteratively
- Creates its own tools and scripts for repetitive tasks
- **Devin Wiki** — indexes the repository for contextual memory

**Devin 2.0 multi-agent:**

- A lead agent can delegate sub-tasks to parallel Devin instances
- **Interactive Planning** — proposes a detailed plan, allows human modification before execution
- **Devin Search** — agentic deep codebase exploration tool

> **Trade-off chosen:** Maximum autonomy and quality at very high latency. Devin optimizes for "fire and forget" tasks where the user doesn't need a real-time response.

---

## 5. Replit Agent: Multi-Agent with Explicit Verifier

**URLs:**

- https://www.langchain.com/breakoutagents/replit
- https://blog.replit.com/automated-self-testing
- https://www.zenml.io/llmops-database/building-reliable-ai-agents-for-application-development-with-multi-agent-architecture

**Architecture:** The only major system using an explicit multi-agent split with a dedicated verifier:

- **Manager Agent** — oversees workflow, coordinates
- **Editor Agents** — handle specific coding tasks
- **Verifier Agent** — checks quality, manages user interaction

**LLM calls per query:** Multiple (at minimum 3 — manager + editor + verifier), often many more with iteration.

**Reflection/Verification:** **Dedicated, separate verifier agent — not inline.** The verifier:

- Uses REPL-based execution + browser automation to validate functionality
- Prevents "Potemkin interfaces" (UI that looks correct but lacks underlying logic)
- Frequently falls back to the user for feedback (human-in-the-loop by design)

**Key unique pattern:** **Custom DSL for tool invocation** — instead of standard function-calling APIs, Replit uses a restricted Python-based DSL to invoke 30+ tools. This reportedly improves execution accuracy for complex arguments.

**Latency Techniques:**

- LLM-based memory compression and trajectory truncation
- XML tags for prompt delineation (aligns with model training distributions)
- LangSmith integration for bottleneck identification

> **Trade-off chosen:** Reliability and correctness via explicit verification, at the cost of more LLM calls and higher latency.

---

## 6. LangGraph Patterns for Reducing Latency

**URLs:**

- https://ritik-chopra28.medium.com/langgraph-parallelization-and-routing-slashed-ai-latency-by-54-2df39d7a15ac
- https://dasroot.net/posts/2026/04/agent-architectures-react-plan-execute-graph-agents/
- https://medium.com/@timarkanta.sharma/architecting-multi-agent-systems-with-langgraph-patterns-trade-offs-and-real-world-design-ba8c535c6b35
- https://www.langchain.com/blog/building-langgraph

### ReAct vs Plan-and-Execute

| Dimension | ReAct | Plan-and-Execute |
|---|---|---|
| **Best for** | Simple, direct tasks | Complex, multi-step tasks |
| **LLM calls** | Fewer (single reasoning loop) | More (plan generation + execution per step) |
| **Latency** | Lower | Higher (sequential planning + execution) |
| **Error recovery** | Inline (model adapts per turn) | Re-plan or abort |
| **When to use** | Most RAG queries, tool selection | Multi-hop research, complex workflows |

### Key Latency Optimization Patterns

**Parallelization (up to 54% latency reduction):**

- Identify nodes with no data dependencies → run concurrently
- LangGraph's execution model supports this natively with safe parallelization

**Router/Dispatcher Pattern:**

- Use a non-LLM router (keyword matching, intent classifier) to dispatch simple queries directly
- Avoids unnecessary LLM calls for straightforward queries
- Example: greeting detection → direct response (no retrieval needed)

**Subgraphs for Modularity:**

- Encapsulate related workflows into subgraphs
- Independently test and optimize specific pipeline segments
- Don't use subgraphs just for the sake of it — only when you need independent lifecycle management

**Streaming for Perceived Latency:**

- Emit intermediate updates token-by-token
- Start downstream processing on partial results

**Memory Management:**

- Sliding windows or summarization instead of full history
- Hierarchical memory (session-level vs. long-term store)
- Keep context lean — every extra token adds latency

**Singleton Clients & Batching:**

- Reuse DB/API clients (avoid re-instantiation overhead)
- Combine similar tool calls into batch operations

### Critical Benchmark: Every Additional Agent Call = 1-3s Latency

A reflection loop with multiple iterations easily pushes response times beyond 20 seconds. Sub-5s end-to-end latency requires aggressive parallelization and minimizing sequential LLM hops.

---

## 7. General Industry Patterns — Synthesis

### Inline Reflection vs Separate Reflection Node

**URLs:**

- https://medium.com/@sprarthana.ps/the-reflective-pattern-how-two-llm-calls-outperform-one-76dc99702fca
- https://galileo.ai/blog/self-reflection-in-language-models
- https://arxiv.org/html/2506.04301v2

| Pattern | Quality Impact | Latency Impact | Token Cost |
|---|---|---|---|
| **No reflection** (single pass) | Baseline | Lowest | 1x |
| **Inline reflection** (model self-evaluates within same call) | +10-20% on complex tasks | Minimal overhead | 1.2-1.5x |
| **Separate reflection** (second LLM call as critic) | +20-40% on specific domains (e.g., 60%→82% in one benchmark) | +1-3s per reflection call | 2-3x |
| **Evaluator-Optimizer loop** (iterative until threshold) | Highest | Highest (multiplicative) | 3-10x |

**Industry consensus:** Use inline reflection (via extended thinking / chain-of-thought) as the default. Only add separate reflection when you have evidence of systematic quality failures that inline reasoning can't catch.

### The "Simplicity First" Rule (Anthropic's Official Guidance)

Anthropic's documented hierarchy:

1. **Start with a single LLM call** — optimize with retrieval and in-context examples
2. **Add workflows** (prompt chaining, routing, parallelization) for predictable multi-step processes
3. **Use agents** (autonomous tool-use loops) only for open-ended problems
4. **Scale to multi-agent** only when single agents demonstrably fail (heavy parallelization, context overflow, multi-domain)

### Single-Agent vs Multi-Agent RAG Cost Comparison

| Metric | Single-Agent | Multi-Agent |
|---|---|---|
| **Token usage** | Baseline | 4-15x higher |
| **Latency** | 1-5s typical | 10-60s+ typical |
| **Debugging** | Linear trace analysis | Distributed system observability |
| **Reliability** | Predictable | Emergent behaviors, cascade failures |
| **Best for** | Lookup, extraction, simple Q&A | Multi-hop, cross-domain, parallel research |

Multi-agent systems show **+81% performance on parallelizable tasks** but up to **70% degradation on sequential ones**.

---

## 8. Comparative Summary Table

| System | Architecture | LLM Calls/Query | Reflection | Latency Strategy | Quality Strategy |
|---|---|---|---|---|---|
| **Claude Code** | Single loop + on-demand sub-agents | 1-50+ (varies) | Inline (extended thinking) | Parallel tools, effort levels, prompt caching, compaction | More tokens = better quality; sub-agents for context management |
| **Claude Research** | Orchestrator-worker (multi-agent) | 50-200+ | Inline per agent | 3-5 parallel sub-agents, parallel tool calls | 15x tokens; lead agent + specialized subagents |
| **Bolt.new** | Single pass + in-browser execution | 1 (typically) | None | WebContainer (zero network latency for execution) | User feedback loop instead of self-correction |
| **OpenAI Agents SDK** | Runner-based loop + handoffs | 1-many (varies) | Optional (guardrails) | Parallel tool calls, durable execution | Agents-as-tools composition |
| **OpenAI Deep Research** | Plan-Act-Observe (o3) | 30-60+ iterations | Inline (o3 reasoning) | None (designed for thoroughness) | Extended reasoning chains, convergence detection |
| **Cursor** | Single loop + optional Plan Mode | 1-30+ | Inline (tool feedback) | Background context, semantic search | Verifiable goals (linters, tests, types) |
| **Windsurf** | Single loop (Cascade) | Multiple turns | Inline | Multiple specialized models, cross-session memory | Deep IDE integration |
| **Devin** | Autonomous plan-execute-verify | Dozens-hundreds | Inline self-correction (CI/linter) | Multi-agent parallelism (Devin 2.0) | Interactive planning, knowledge base, iterative fixing |
| **Replit** | Multi-agent (Manager/Editor/Verifier) | 3+ per interaction | Separate verifier agent | Memory compression, trajectory truncation | REPL-based execution verification, explicit verifier |
| **LangGraph ReAct** | Single loop with tool calls | 1-10+ per query | Inline | Parallelization, routing, streaming | Tool feedback loop |
| **LangGraph Plan-Execute** | Plan node → Execute loop | 2+ (plan + execute) | Optional separate node | Subgraphs, parallel execution | Explicit planning step |

---

## 9. Key Takeaways for Your Architecture

1. **The industry overwhelmingly favors single-loop agents with inline reflection** — Claude Code, Cursor, Windsurf, Bolt.new, and OpenAI's Agents SDK all use this pattern. Only Replit uses an explicit separate verifier.

2. **Sub-agents are used for context management, not verification** — When Claude Code spawns a sub-agent, it's to get a fresh context window and return a compressed summary, not to "verify" the main agent's work.

3. **Parallelization is the #1 latency lever** — Running independent tool calls concurrently (not sequentially) yields 40-54% latency reductions without sacrificing quality.

4. **Extended thinking / chain-of-thought replaces separate reflection nodes** — Modern models (Claude with extended thinking, o3 with reasoning) can self-evaluate inline. Adding a separate LLM call for reflection adds 1-3s and 2-3x tokens with diminishing returns.

5. **"Start simple, scale intelligently"** — Anthropic's official guidance. A well-prompted single agent with good tools beats a poorly-designed multi-agent system. Multi-agent is justified only for heavy parallelization or context overflow.

6. **Verification through execution, not through LLM judgment** — Cursor, Devin, and Replit all verify via running tests/linters/type checkers rather than asking another LLM "is this correct?" This is faster and more reliable than LLM-as-judge for code.

7. **Token usage explains 80% of performance variance** — Anthropic's research finding. Spending more tokens (via more thorough search, more tool calls) matters more than architectural complexity.

---

That's the complete research. The dominant pattern across the industry is clear: **single agent loop with inline reflection, parallel tool execution, and sub-agents only for context management** — not for verification or quality gates. The only outlier is Replit, which explicitly uses a separate verifier agent, and they trade higher latency for that reliability guarantee.

---
---

# Part II: Extended Research & Deep Dives

The sections above cover the major coding-agent products and the core orchestration patterns. The following sections add the **foundational taxonomy**, **additional production systems**, **RAG-specific patterns**, and the **cross-cutting concerns** (memory, tools, HITL, evaluation, failure modes, security) that any production agent architecture must address — especially one built on LangGraph for retrieval workloads.

---

## 10. Anthropic's Canonical Workflow Patterns (The Reference Taxonomy)

**Source:** Anthropic, "Building Effective Agents" (December 19, 2024) — the de facto industry reference for agent system design.

**URL:** https://www.anthropic.com/engineering/building-effective-agents

### The Workflow / Agent Distinction

Anthropic draws a sharp line:

- **Workflows** — LLMs and tools orchestrated through **predefined code paths**. Predictable, debuggable, lower cost.
- **Agents** — LLMs **dynamically direct their own processes and tool use**, retaining control over how they accomplish tasks. Higher quality on open-ended problems, but higher latency and cost.

> **Core philosophy:** "Successful implementations use simple, composable patterns rather than complex frameworks." Start with the simplest solution; only increase complexity when measured failure justifies it.

### The Five Canonical Patterns

#### 10.1 Prompt Chaining

Sequential pipeline where each LLM call processes the output of the previous one.

```
Input → LLM 1 → (gate/check) → LLM 2 → (gate/check) → LLM 3 → Output
```

**When to use:** Tasks that decompose cleanly into fixed sub-steps (e.g., outline → draft → polish; translate → verify → format). Programmatic gates between calls let you fail fast.

**Trade-off:** Higher accuracy per step at the cost of latency proportional to chain length.

#### 10.2 Routing

A classifier (LLM or non-LLM) directs an input to one of several specialized downstream handlers.

```
Input → Router → ┬→ Handler A (specialized prompt + tools)
                 ├→ Handler B
                 └→ Handler C
```

**When to use:** Distinct categories of input that benefit from separate handling (refunds vs. technical support vs. general Q&A). A non-LLM router (keyword / intent classifier) is the single biggest latency win when applicable.

**Trade-off:** Misclassification cascades — a wrong route produces a confidently wrong answer. Mitigate with confidence thresholds and fallback to a generalist handler.

#### 10.3 Parallelization

Two flavors:

- **Sectioning** — split a task into independent sub-tasks, run in parallel, aggregate
- **Voting** — run the same task N times, take majority / best result (self-consistency)

```
                ┌→ Worker 1 ┐
Input → Split → ├→ Worker 2 ├→ Aggregate → Output
                └→ Worker 3 ┘
```

**When to use:** Independent sub-tasks (sectioning) or quality-critical decisions where multiple perspectives reduce variance (voting). Documented to deliver up to **54% latency reduction** when sub-tasks have no data dependencies.

**Trade-off:** N× token cost for voting; coordination overhead for sectioning.

#### 10.4 Orchestrator-Workers

A central LLM **dynamically** decomposes the task and delegates to worker LLMs (subtasks not known up-front).

```
                  ┌→ Worker 1 ┐
Orchestrator ────→├→ Worker 2 ├→ Synthesizer (often the orchestrator itself)
                  └→ Worker N ┘
```

**Distinction from parallelization:** In parallelization the splits are predefined; in orchestrator-workers the orchestrator decides what subtasks to spawn at runtime.

**When to use:** Complex tasks where you can't predict the sub-task structure ahead of time — Anthropic's Claude Research feature is the canonical example, as is Claude Code's `Task` sub-agent tool.

**Trade-off:** Highest cost and latency of the workflow patterns; requires careful prompt engineering for the orchestrator to produce reasonable decompositions.

#### 10.5 Evaluator-Optimizer

One LLM generates a response; a second LLM evaluates it against criteria; the loop continues until quality threshold is met.

```
Input → Generator → Output → Evaluator → ┬→ (pass) → Final
                       ↑                   └→ (fail + critique) ─┐
                       └───────────────────────────────────────────┘
```

**When to use:** Tasks with **clear evaluation criteria** that the model can articulate (translation quality, complex search refinement, code passing tests). The evaluator must be measurably better at judging than the generator is at producing — otherwise you just amplify the same biases.

**Trade-off:** 3-10× token cost; iteration cap is essential to prevent runaway loops.

### Decision Hierarchy

Anthropic's documented progression (use the lowest tier that solves your problem):

1. **Single LLM call** with retrieval and in-context examples
2. **Workflow** (chaining, routing, parallelization) for predictable multi-step processes
3. **Agent** (autonomous tool-use loop) for open-ended problems
4. **Multi-agent** only when single agents demonstrably fail (heavy parallelization needs, context overflow, multi-domain expertise)

---

## 11. Other Production Coding Agents

### 11.1 Aider

**URLs:**

- https://aider.chat/2023/10/22/repomap.html
- https://aider.chat/docs/repomap.html
- https://github.com/Aider-AI/aider

**Architecture:** Terminal-based pair-programmer with two distinguishing features:

1. **Tree-sitter Repository Map** — parses 100+ languages into syntax trees, extracts symbol declarations, builds a dependency graph, and ranks symbols using a **PageRank-like algorithm** to fit the most relevant code into a token budget. Implemented in `aider/repomap.py` with the `RepoMap` class managing token budgets, caching, and dynamic optimization based on chat context.
2. **Architect/Editor Pattern** — a two-model split where a **reasoning model** (the "architect") plans changes and a separate **editing model** applies them in a structured diff format. This pattern hits **85% on Aider's code editing benchmark**.

**Edit formats:** Whole-file, unified diff, and a custom **udiff** micro-diff format optimized for LLM-generated patches.

**Why it matters:** Aider's repo-map is one of the most copied ideas in the agent ecosystem — Cursor's codebase indexing, Cline's `@file` references, and many other tools borrow the basic insight that a PageRank-ranked symbol map beats raw RAG over source code.

### 11.2 GitHub Copilot Coding Agent

**URLs:**

- https://github.blog/2026/02/whats-new-with-github-copilot-coding-agent/
- https://github.blog/changelog/2026-03-05-copilot-code-review-now-runs-on-an-agentic-architecture

**Architecture:** Issue-to-PR autonomous agent that runs on **GitHub Actions** infrastructure (GA on VS Code and JetBrains as of March 2026).

**Workflow:**

1. User assigns a GitHub issue to Copilot
2. Agent provisions a runner, clones the repo, gathers context via agentic tool-calling
3. Writes code, runs tests, opens a PR
4. **Self-review loop** — runs Copilot code review on its own changes and iterates before requesting human review
5. Triggers code scanning, secret scanning, and dependency vulnerability checks before PR opens

**Five-component architecture:** Instructions, Agent Skills, Custom Agents, Hooks, and the Copilot SDK.

**Model selection:** Per-task model routing — fast/cheap models for unit tests, larger models for complex refactors.

**Why it matters:** First major demonstration of an **issue-as-input** agent at platform scale. The self-review loop before human review is the key innovation — it pushes the inline-vs-separate-verification debate toward "separate verification, but only when it's the same model self-critiquing in a different role."

### 11.3 OpenAI Codex (Cloud Agent)

**URLs:**

- https://developers.openai.com/codex/sandbox
- https://openai.com/index/unrolling-the-codex-agent-loop

**Architecture:** Two-phase containerized execution model in OpenAI-managed isolated containers.

**Two-phase runtime:**

- **Setup phase** — has network access, installs dependencies, secrets are available
- **Agent phase** — **runs offline by default**; secrets removed before this phase begins

**Two-layer security controls:**

1. **Sandbox mode** — what Codex *can* do (write paths, network access)
2. **Approval policy** — when Codex *must ask* before acting; destructive operations always require approval

**Agent loop:** Standard ReAct-style — accept input → craft prompt → query model → execute tool calls in sandbox → repeat until final response. Uses **prompt caching** and **context compaction** to manage growing context. Tool execution flows through **MCP servers** and shell commands.

**Why it matters:** Codex Cloud's two-phase model (network-on for setup, network-off for execution) is the cleanest known mitigation for **supply-chain prompt injection** — by the time the agent starts thinking, it can't `curl evil.com`.

### 11.4 Google Jules

**URLs:**

- https://jules.google/
- https://blog.google/technology/google-labs/jules

**Architecture:** Asynchronous coding agent that clones a repo into a **dedicated Google Cloud VM** per task.

**Key components:**

- **Cloud VM execution** — full repo cloned into isolated VM; full filesystem access for the agent inside the boundary
- **Intelligence engine** — Gemini 2.5 Pro (free tier) / Gemini 3 Pro (Pro tier)
- **Parallel task execution** — each task is its own VM; concurrent execution scales across teams and monorepos
- **GitHub integration** — assigned via GitHub issues, presents execution plan for review, submits PRs
- **Privacy guarantee** — does not train on private repo data

**Capabilities:** Dependency upgrades, bug fixing, feature implementation, test writing, plus **audio changelogs** summarizing changes (a unique modality for code review).

**Why it matters:** Jules and Codex Cloud represent the **"fire and forget" tier** above Cursor/Windsurf — designed for tasks where you check back in 10 minutes, not 10 seconds. The VM-per-task model is the strongest isolation guarantee in the coding-agent space.

### 11.5 Sourcegraph Amp (formerly Cody Agent)

**URLs:**

- https://sourcegraph.com/amp
- https://vibecodedthis.com/reviews/sourcegraph-cody-review-2026/

**Architecture:** CLI-first agent (VS Code extension deprecated early 2026) backed by Sourcegraph's code search platform.

**Three operating modes:**

- **Smart mode** — unconstrained SOTA model use (Claude Opus 4.6 primary)
- **Rush mode** — faster, cheaper for small tasks
- **Deep mode** — extended thinking with GPT-5.3/5.4 Codex for complex problems

**Multi-model:** Claude Opus 4.6, GPT-5.3/5.4, DeepSeek, Gemini, Mistral — chosen per task or compliance need.

**Differentiator — Cross-Repository Intelligence:** Amp's defining feature is the ability to trace code usage **across microservices, shared libraries, and API boundaries** using Sourcegraph's index. Most coding agents are single-repo; Amp is multi-repo native.

**Context window:** 200k tokens. Supports version-controlled threads with shareable links.

**Why it matters:** The only major coding agent designed around **organization-scale code search** rather than single-repo context. Critical for monorepos, microservices architectures, and migration projects that span multiple codebases.

### 11.6 v0 / Lovable (UI-Generation Agents)

**URLs:**

- https://nextfuture.io.vn/blog/v0-dev-vs-bolt-new-vs-lovable-comparison-2026
- https://emergent.sh/learn/v0-vs-lovable-vs-bolt

| Aspect | **v0 (Vercel)** | **Bolt** | **Lovable** |
|---|---|---|---|
| **Scope** | UI components only | Full-stack prototypes | Full-stack MVPs |
| **Runtime** | Browser preview | WebContainer (Node.js in browser) | Sandboxed React + Vite preview |
| **Code stack** | shadcn/ui + Tailwind + TypeScript | React, Next.js, Vue, Svelte, Astro, Remix | React + Vite + Tailwind + Supabase |
| **Code quality** | Production-ready | Good | Premium/polished |
| **Speed** | Component-level | Fastest (~90s) | 3-4 minutes |
| **Backend** | None | Integrated | Integrated (Supabase) |
| **Deployment** | Vercel | Netlify / Cloudflare | Lovable Cloud / custom |

**Why it matters:** These represent the **"vibe coding" tier** — natural-language-to-app generation where the agent's job is one-shot generation with user-feedback iteration, not autonomous self-correction. Architecturally similar to Bolt.new (Section 2): single-pass generation, runtime feedback through immediate execution, no separate verifier.

### 11.7 Manus AI

**URLs:**

- https://arxiv.org/html/2505.02024v3
- https://medium.com/@pankaj_pandey/inside-manus-the-architecture-that-replaced-tool-calls-with-executable-code-d89e1caea678

**Architecture:** Three-agent system inside a sandboxed cloud VM with the **CodeAct paradigm**.

**Three coordinated agents:**

1. **Planner Agent** — decomposes requests into sub-tasks, creates step-by-step plans
2. **Execution Agent** — executes via code, tools, web browsing
3. **Verification Agent** — reviews outputs for accuracy and completeness

**CodeAct paradigm:** Instead of rigid JSON tool calls, the model **generates executable Python code** as its action mechanism. This solves the common failure mode where agents *describe* what they would do rather than actually executing.

**Sandbox:** Per-session dedicated cloud VM with full filesystem, terminal, and Chromium browser access. **Contextual state machine** masks invalid actions to reduce hallucinations and infinite loops.

**Multi-model:** Claude, Qwen, others depending on task.

**2026 status:** Launched March 2025; acquired by Meta for $2B in December 2025; **GAIA benchmark 86.5%** vs OpenAI Deep Research's 74.3%; processed 147 trillion tokens; typical task completion 4-15 minutes.

**Why it matters:** Manus is the strongest current evidence that **CodeAct (code as action) outperforms JSON tool-calling** for complex multi-step tasks — code is more expressive (loops, conditionals, composition) than a sequence of discrete JSON tool calls. HuggingFace's Smolagents adopts the same pattern.

---

## 12. Multi-Agent Orchestration Frameworks

### 12.1 Microsoft AutoGen & Magentic-One

**URLs:**

- https://arxiv.org/html/2411.04468v1
- https://www.microsoft.com/en-us/research/articles/magentic-one-a-generalist-multi-agent-system-for-solving-complex-tasks/

**AutoGen** is Microsoft Research's conversational multi-agent framework. Agents communicate through **natural-language dialogue** rather than structured handoffs. Patterns include sequential, group chat, nested chat, and custom arrangements. Code execution happens in sandboxed environments.

**Magentic-One** is a generalist multi-agent system built on AutoGen with a clear orchestrator-worker structure:

- **Orchestrator agent** — plans, tracks progress, re-plans on error
- **WebSurfer** — browser navigation and interaction
- **FileSurfer** — file system navigation and reading
- **Coder** — writes code
- **ComputerTerminal** — executes code in a shell

**Performance:** Statistically competitive on **GAIA, AssistantBench, and WebArena** benchmarks without core modifications. Modular plug-and-play design.

**Why it matters:** Magentic-One's **ledger-based orchestrator** (it maintains a structured task ledger and progress log) is a notable variation on the orchestrator-workers pattern — the orchestrator doesn't just dispatch, it explicitly tracks state across worker calls.

### 12.2 CrewAI

**URLs:** https://is4.ai/blog/our-blog-1/autogen-vs-crewai-comparison-2026-332

**Architecture:** Role-based collaboration framework. Each agent has a **role**, **goal**, and **backstory** that mimic human team dynamics. Process-driven: tasks flow through a defined sequence (sequential or hierarchical "crew" configurations).

**Strengths:** Business-process automation, content generation, anything where human-team metaphors map cleanly onto the workflow.

**Weakness vs AutoGen:** Less flexibility for emergent agent communication; the role/process structure can be over-specified for exploratory tasks.

### 12.3 HuggingFace Smolagents (CodeAct Pattern)

**URLs:**

- https://github.com/huggingface/smolagents
- https://huggingface.co/docs/smolagents

**Architecture:** Lightweight (~1,000 lines of core logic) framework with two agent types:

- **CodeAgent** — writes actions in **Python code** (CodeAct pattern, like Manus)
- **ToolCallingAgent** — uses traditional JSON tool-calling

**Multi-axis agnosticism:**

- **Model-agnostic** — Transformers, Ollama, HF inference, OpenAI, Anthropic via LiteLLM
- **Modality-agnostic** — text, vision, video, audio
- **Tool-agnostic** — MCP servers, LangChain tools, HF Spaces

**Sandboxing:** Modal, Blaxel, E2B, Docker, Deno/WebAssembly.

**Multi-agent:** Sub-agents passed via `managed_agents` parameter.

**Why it matters:** Smolagents is the cleanest open-source implementation of **CodeAct**. The key empirical claim (shared with Manus) is that code-as-action reduces tool-call counts by ~30% compared to JSON tool-calling on the same tasks, because a single code block can express what would take 3-5 sequential JSON tool calls.

### 12.4 Framework Comparison

| Framework | Comm. Model | Best For | Weakness |
|---|---|---|---|
| **AutoGen** | Conversational | Research, flexible multi-agent experiments | Less prescriptive — easy to build something that doesn't converge |
| **Magentic-One** | Orchestrator + ledger | General-purpose web/file/code tasks | Complexity overhead for simple tasks |
| **CrewAI** | Role-based process | Business automation, content workflows | Rigid for exploratory work |
| **Smolagents** | CodeAct (or JSON) | Lightweight production agents, code-heavy actions | Less mature ecosystem than LangGraph |
| **LangGraph** | Graph (nodes + edges) | Stateful, durable, observable workflows | Steeper learning curve; opinionated state model |
| **OpenAI Agents SDK** | Runner + handoffs | OpenAI-stack production deployments | Tightly coupled to OpenAI ecosystem |

---

## 13. Agentic RAG Patterns

This section is the most directly relevant to the `langgraph-retrieval-agents` repository.

**URLs:**

- https://medium.com/@mjgmario/agentic-rag-and-graphrag-2026-4d31a390ef1a
- https://fordelstudios.com/research/agentic-rag-production-retrieval-control-loop-2026
- https://medium.com/@rakeshmore_97079/stop-arguing-about-rag-a-decision-playbook-for-vanilla-self-rag-graph-rag-and-agents-325c42a3c7dc

### 13.1 The Spectrum from Vanilla RAG to Agentic RAG

The 2026 production landscape spans a clear maturity spectrum:

```
Vanilla RAG ──→ Hybrid + Reranker ──→ Self-RAG ──→ CRAG ──→ Adaptive RAG ──→ Agentic RAG ──→ GraphRAG
   (1 call)         (1 call + BM25)    (loop)      (loop)    (router+loop)    (full loop)    (graph idx)
```

**Key insight (2026 production data):** Single-shot RAG systems show **17% hallucination rates in production** (Shopify case study), primarily due to retrieval failures rather than model issues. This is what motivates everything to the right of "Vanilla RAG" on the spectrum.

### 13.2 Self-RAG

**Pattern:** The model generates **reflection tokens** that decide:

1. Whether to retrieve at all (`Retrieve` token)
2. Whether each retrieved document is relevant (`IsRel` token)
3. Whether the generated response is supported by the retrieval (`IsSup` token)
4. Overall response usefulness (`IsUse` token)

**LLM calls:** 1 generation + N relevance evaluations + 1 final synthesis (variable based on retrieval count).

**Strength:** Highest accuracy with reasonable cost. Strong middle-ground choice.

**Implementation in LangGraph:** Natural fit — each reflection token type maps to a conditional edge.

### 13.3 Corrective RAG (CRAG)

**URL:** https://huggingface.co/papers/2401.15884

**Pattern:** Adds an explicit **retrieval evaluator** (typically a lightweight T5 model) that scores retrieval confidence and triggers one of three corrective paths:

| Confidence | Action |
|---|---|
| **Correct** (above threshold) | Knowledge refinement (decompose-then-recompose) → generation |
| **Incorrect** (below threshold) | Trigger **web search** as fallback → re-retrieve |
| **Ambiguous** (middle) | Combine both — use refined corpus retrieval + web search |

**Decompose-then-Recompose:** For "Correct" documents, CRAG splits each into sentence-level **strips**, has an LLM judge score each strip for query relevance, then recombines only the relevant strips. This filters noise *within* relevant documents (most RAG systems treat documents as atomic).

**Why it matters:** CRAG is the canonical pattern for **graceful retrieval degradation** — when the corpus doesn't have the answer, fall back to a different source rather than hallucinating from irrelevant chunks. The decompose-then-recompose step also addresses context rot at the document level.

### 13.4 Adaptive RAG

**Pattern:** A query classifier (often a fine-tuned smaller model) routes incoming queries to one of:

- **No retrieval** — model knows the answer; direct generation
- **Single-step RAG** — straightforward factoid; one retrieval pass
- **Multi-step RAG** — complex reasoning; iterative retrieval with query rewriting

**LLM calls:** 1 (classifier) + variable based on path.

**Strength:** Cost optimization — avoids expensive multi-hop retrieval for simple queries. This is the **router pattern (10.2)** applied to RAG specifically.

### 13.5 GraphRAG

**Pattern:** Build an **entity-relationship graph** on top of (or alongside) a vector index. Retrieval becomes graph traversal informed by vector similarity:

1. Identify seed entities via vector search
2. Traverse the graph N hops to gather connected entities and relationships
3. Optionally summarize community subgraphs at multiple resolutions
4. Inject the resulting subgraph (entities + relationships + summaries) as context

**Strength:** Up to **99% retrieval accuracy on topic-summarization tasks** where the answer requires synthesizing across many related documents. Excels at "Tell me everything about X" queries that flat vector search fragments.

**Cost:** Significant upfront knowledge engineering — entity extraction, relationship inference, graph maintenance as the corpus changes.

**When to use:** Relationship-aware queries, consistency-critical domains (compliance, medical, legal), corpus where the *connections* between facts are as important as the facts themselves.

### 13.6 Hybrid Search + Reranker (The 2026 Production Default)

This is where most production systems actually live, regardless of which pattern they describe themselves as using:

```
Query → ┬→ BM25 keyword search ─┐
        │                        ├→ Top-K candidate pool → Cross-encoder reranker → Top-N → LLM
        └→ Vector semantic search ┘
```

**Why it dominates:** BM25 catches exact-match terminology (model numbers, code identifiers, proper nouns) that embeddings often miss; vector search catches semantic paraphrases that BM25 misses; the cross-encoder reranker resolves the relevance ordering with much higher precision than the initial retrievers.

**Practical defaults:** Top-50 candidates from each retriever → deduplicate → cross-encoder reranker (e.g., Cohere Rerank, BGE reranker, Jina) → top 5-10 to the LLM.

### 13.7 Comparative Summary

| Pattern | LLM Calls | Latency | Token Cost | Best For |
|---|---|---|---|---|
| **Vanilla RAG** | 1 | Lowest | 1× | Simple lookup, prototypes |
| **Hybrid + Reranker** | 1 (+ rerank model) | Low | 1.1× | The production default for most RAG |
| **Self-RAG** | 2-5 | Medium | 2-3× | Quality-sensitive Q&A with measurable reflection signal |
| **CRAG** | 2-5 + web search | Medium-High | 2-4× | Domains where retrieval failures are common; needs fallback |
| **Adaptive RAG** | 1 + classifier + path-dependent | Variable | 1-3× | Mixed query complexity; cost optimization |
| **Agentic RAG** | 5-20+ | High | 4-10× | Multi-hop reasoning, dynamic tool selection |
| **GraphRAG** | 1-3 + graph traversal | Medium (after build) | 2× + index cost | Relationship queries, summarization, consistency |

> **Industry pragmatism (2026):** Most teams ship Hybrid + Reranker first, then layer on Self-RAG-style reflection or CRAG-style fallback only when production telemetry shows specific failure modes. Jumping straight to Agentic RAG or GraphRAG without first solving retrieval-quality basics is a common — and expensive — mistake.

---

## 14. Memory Architectures

**URLs:**

- https://www.letta.com/blog/memory-blocks
- https://medium.com/@piyush.jhamb4u/stateful-ai-agents-a-deep-dive-into-letta-memgpt-memory-models-a2ffc01a7ea1
- https://www.mindstudio.ai/blog/claude-code-source-leak-three-layer-memory-architecture/

### 14.1 The Three-Layer Pattern (Claude Code)

The Claude Code leak revealed a three-tier memory hierarchy that has become an industry reference:

| Layer | Scope | Loaded When | Example |
|---|---|---|---|
| **User** | Cross-project, per-machine | Every session | `~/.claude/CLAUDE.md` — personal coding preferences |
| **Project** | Per-repo, shared with team | When inside repo | `<repo>/CLAUDE.md` — repo conventions, build commands |
| **Local** | Per-repo, machine-local | When inside repo | `<repo>/CLAUDE.local.md` — gitignored personal overrides |

All three layers are concatenated into the system prompt at session start and **prompt-cached** so they don't recompute per turn.

**Why this works:** Clear separation of *whose* preferences (user) vs *what's true about this codebase* (project) vs *what's true on this machine right now* (local) — and all three are human-readable Markdown that humans can edit directly.

### 14.2 MemGPT / Letta — Memory as an Operating System

**URLs:** https://blog.smeuse.org/posts/memgpt-letta-stateful-agents

Letta (the production framework born from the MemGPT paper) treats memory as an OS treats virtual memory — a tiered hierarchy with explicit tools to move data between tiers.

| Tier | OS Analogy | Always In Context? | Storage |
|---|---|---|---|
| **Core memory** | RAM | ✅ Always visible | Memory blocks (label + description + value, with char limits) |
| **Recall memory** | L2 cache | On semantic/date retrieval | Conversation history with vector index |
| **Archival memory** | Disk | On explicit query | Long-term docs, history artifacts, user knowledge |

**Self-editing tools:** `core_memory_append`, `core_memory_replace`, `memory_insert`, `memory_rethink`, `memory_apply_patch` — the agent autonomously promotes/demotes information between tiers.

**Additional features:** Inner thoughts (private reasoning not visible to user), heartbeat-based looping for multi-step workflows, formal context compilation (state → prompt).

### 14.3 Memory Strategy Comparison

| Strategy | How It Works | Pro | Con | Best For |
|---|---|---|---|---|
| **Sliding window** | Keep last N turns, drop the rest | Simple, predictable token cost | Loses old decisions; breaks long tasks | Short interactive sessions |
| **Summarization (compaction)** | When context fills, LLM summarizes oldest portion | Preserves decisions, bounded cost | Summary loss compounds; lossy | Long single-session tasks (Claude Code, Cursor) |
| **Vector recall** | All history in vector store, retrieve top-K per turn | Unbounded history, selective recall | Retrieval can miss; latency per turn | Cross-session continuity |
| **Three-layer (Claude Code)** | Static markdown files concatenated | Human-editable, deterministic | Doesn't grow autonomously | Coding agents in a repo context |
| **MemGPT / Letta** | OS-style tiered with self-editing | Stateful across sessions, autonomous | Complex; tool-call overhead | Long-running personal assistants |
| **Hierarchical (session + long-term)** | Hot context for session, vector store for long-term | Best of both | Two systems to maintain | Production assistants |

### 14.4 The Compaction Pattern in Detail

When context approaches the model's effective window (note: **effective** ≠ stated max — see Context Rot in §18), Claude Code triggers automatic compaction:

1. Identify the oldest "compactable" portion (everything before the most recent N exchanges)
2. Generate a structured summary preserving: user's original goal, key decisions made, files modified, errors encountered, current task state
3. Replace the compacted portion with `<previous_conversation_summary>` block
4. Keep the recent N exchanges verbatim

**Critical detail:** The summary prompt is a separate, non-streaming LLM call optimized for fidelity. The agent is *paused* during compaction.

---

## 15. Tool Design Principles for Agents

**URLs:**

- https://medium.com/@techwithibrahim/writing-effective-tools-for-ai-agents-production-lessons-from-anthropic-99ea76a7fcf0
- https://zylos.ai/research/2026-01-05-ai-agent-tool-design

> Tools are the *contract* between deterministic systems and non-deterministic agents. They must be designed for the agent's failure modes, not for human ergonomics.

### 15.1 Naming & Namespacing

- **Use domain prefixes**: `conversation_get`, `conversation_search` — not `get`, `search`. Prevents tool-name collisions and gives the agent a hint about tool relationships.
- **Verb-object naming**: `read_file`, not `file_reader`. Models trained on instruction-following parse imperative names better.
- **Avoid synonyms**: pick `search` *or* `query` *or* `find` and stick to it across the API. Synonyms make the agent guess.

### 15.2 Search-Focused, Not List-All

Replace `list_all_X` with `search_X(query, limit)`. List-all tools are context-overflow factories — they encourage the agent to dump everything into context "just in case." Forcing a query parameter forces the agent to be specific.

### 15.3 Response Format Control

Expose a `response_format` parameter (e.g., `concise` ≈ 500 tokens, `detailed` ≈ 2000 tokens) so the agent can ask for less when it doesn't need more. This is a 2-5× token saving on read-heavy tools.

### 15.4 Bounded Output

- Cap responses at ~25,000 tokens (anything larger is almost always a sign the agent should have searched more narrowly)
- Implement pagination with stable cursors
- Provide `truncated: true` and `next_cursor` fields explicitly

### 15.5 Idempotency

Tool calls must be **safe to retry**. Agents will retry on transient errors, on partial output, on its own confusion about whether the call succeeded. Non-idempotent tools (e.g., "send email", "create ticket") need explicit idempotency keys.

### 15.6 Structured Errors, Not Exceptions

- **Bad:** Tool throws an exception that surfaces as an MCP protocol-level error → agent sees "tool failed" with no detail and gives up or retries identically
- **Good:** Tool returns `{ ok: false, error: { code, message, suggestion } }` in the result body → agent reads the suggestion, adjusts, retries differently

This is the single highest-ROI change for agent reliability.

### 15.7 Detailed Descriptions

Anthropic recommends **3-4 sentences minimum** per tool description, covering:

1. What the tool does (capability)
2. When to use it (vs alternatives)
3. Parameter effects (especially non-obvious ones)
4. Limitations (what it can't do, common pitfalls)

Models route tool selection on the description, not the name. Skimping here directly degrades tool-selection accuracy.

### 15.8 The Model Context Protocol (MCP) Standard

Adopted by both Anthropic and OpenAI in 2025, MCP is now the de facto interop layer: `tools/list` for discovery, `tools/call` for invocation, structured JSON returns. Designing tools as MCP servers from day one means they work across Claude Code, Cursor, Codex, Windsurf, ChatGPT, and any LangChain/LangGraph application.

---

## 16. Human-in-the-Loop Patterns

**URLs:**

- https://langchain-ai.github.io/langgraph/concepts/human_in_the_loop/
- https://arnaudp.dev/two-kinds-of-human-in-the-loop-and-why-langgraph-needs-both/

### 16.1 The Two Kinds of HITL

| Type | Trigger | Human Provides | Example |
|---|---|---|---|
| **Information gap** | Agent is stuck, needs data | Open-ended input | "What's the customer's account ID?" |
| **Authority gap** | Agent has a plan, needs permission | Structured yes/no/edit | "About to delete 47 files. Approve?" |

These require different UX and different state-machine handling. Most failed HITL implementations conflate them.

### 16.2 LangGraph's Interrupt Pattern

LangGraph 0.3+ provides a clean primitive:

```python
from langgraph.types import interrupt, Command

def approval_node(state):
    decision = interrupt({
        "type": "approval",
        "action": state["proposed_action"],
        "rationale": state["rationale"],
    })
    return {"approved": decision == "yes"}

# Resume:
graph.invoke(Command(resume="yes"), config={"configurable": {"thread_id": tid}})
```

**Required components:**

- **`interrupt()`** — pauses graph execution, surfaces a payload to the caller
- **Checkpointer** — `MemorySaver` (dev) / `AsyncPostgresSaver` (prod) persists state during pause
- **`thread_id`** — links the paused run to its eventual resumption
- **`Command(resume=...)`** — resumes the paused graph with human input

### 16.3 Common HITL Workflows

**Plan-Edit-Execute (Cursor Plan Mode, Devin Interactive Planning):**

```
User Input → Plan Node → interrupt(plan) → Human Edits Plan → Resume → Execute
```

**Approval Gate Per Tool (Codex, Claude Code with `--approval-mode`):**

```
Agent Loop → Tool Call → interrupt(tool_call) → Human Approves → Execute Tool → Resume Loop
```

**Time-Travel / Branching:**

LangGraph's checkpointer supports rewinding to any prior state and resuming with a different input — invaluable for debugging "why did the agent decide X?" by re-running from the decision point with a modified prompt.

### 16.4 When NOT to Use HITL

- High-throughput, low-stakes tasks (search, summarization) — HITL latency dominates
- Tasks the human can't meaningfully evaluate faster than the agent (e.g., reviewing 100 generated unit tests)
- When the human will reflexively approve everything ("approval theater") — worse than no HITL because it creates false confidence

---

## 17. Evaluation & Observability Stack

**URL:** https://agenticcareers.co/blog/ai-agent-observability-stack-2026

### 17.1 The 2026 Landscape

| Platform | Best For | Strength | Weakness |
|---|---|---|---|
| **LangSmith** | LangChain / LangGraph teams | Native graph tracing, eval datasets, prompt playground | Tightly coupled to LangChain; pricing scales with traces |
| **Langfuse** | Framework-agnostic, OSS-first | Self-hostable, lightweight SDK, prompt versioning | Less polish than LangSmith on LangGraph specifics |
| **Braintrust** | SaaS teams, CI/CD eval gates | Eval results gate deployment; framework-agnostic via AI Proxy | Smaller ecosystem |
| **Arize** | Enterprise ML + LLM teams | Drift detection, embedding analysis | Heavier setup |
| **Helicone** | Cost monitoring focus | Cheap, simple proxy install | Less depth on agent-specific traces |

For a LangGraph-based retrieval agent, **LangSmith is the path of least resistance**; **Langfuse is the right call if you want self-hosting or a mixed framework stack**.

### 17.2 What to Evaluate

Agent evaluation is a different shape than LLM evaluation. You need to measure both **per-step quality** and **trajectory quality**:

| Layer | Metric Examples | How to Measure |
|---|---|---|
| **Per-LLM-call** | Faithfulness, relevance, toxicity | LLM-as-judge, regex/classifier rules |
| **Per-tool-call** | Selection accuracy, argument validity, success rate | Programmatic checks, golden sets |
| **Per-retrieval** | Recall@K, MRR, faithfulness of generated answer | Labeled eval sets, RAGAS-style metrics |
| **Trajectory** | Did it reach the goal? In how many steps? Cost? | End-to-end test cases with success criteria |
| **Cost & latency** | p50/p95/p99 for each, broken down by node | Tracing platform |
| **Failure modes** | Loops, tool repetition, context overflow, refusals | Trace pattern detection |

### 17.3 LLM-as-Judge: When It Works and When It Doesn't

**Works well for:**

- Fluency, coherence, formatting compliance (model can judge almost as well as a human)
- Faithfulness — does response X match retrieved source Y? (clear comparison task)
- Pairwise ranking (A vs B is easier than absolute scoring)

**Fails for:**

- Code correctness — use a real interpreter / test runner
- Math correctness — use an actual math evaluator
- Factual accuracy on specialized domains — the judge has the same blind spots as the generator
- Anything where the generator and judge are the same model — high false-positive rate due to shared biases

**Industry rule of thumb:** LLM-as-judge for ~70% of evals where correctness is fuzzy; **execution-based verification (tests, linters, type-checkers, real APIs) for the remaining 30% where correctness is binary**. Cursor, Devin, Replit, Codex, and Jules all rely heavily on the latter.

### 17.4 Evaluation as a CI Gate

The mature pattern (Braintrust's positioning, but anyone can build it):

1. Curated eval set lives in version control
2. Every PR runs the eval set against the new prompt/code
3. PR is blocked if regression on key metrics exceeds threshold
4. Approved evals get promoted to production guardrails

Without this loop, prompt changes are flying blind.

---

## 18. Failure Modes & Antipatterns

### 18.1 Context Rot

**URLs:**

- https://www.morphllm.com/context-rot
- https://toolhalla.ai/blog/context-rot-ai-agents-2026

The single most important insight from 2025-2026 production data:

> **Effective context window << stated context window.** A model advertised at 200K tokens often shows significant degradation at 50K, and a cliff between 32K-64K.

**Chroma Research (June 2025) tested 18 frontier models** — *every single one* degrades with increased context length. Average accuracy drops 20-50% between 10K and 100K tokens.

**Three causes:**

1. **Lost-in-the-middle** — transformer attention favors start and end of context; middle information drops 30%+ in recall
2. **Attention dilution** — attention scales O(n²); at 100K tokens the model manages ~10 billion pairwise relationships, diluting signal-to-noise
3. **Distractor interference** — semantically similar but irrelevant content actively misleads (worse than noise)

**Mitigations (the 2026 consensus):**

- **Aggressive compaction** — summarize older history once it exits the recent window
- **Sub-agent delegation** — push complex sub-tasks to fresh contexts (Claude Code's `Task` tool, Anthropic Research's subagents)
- **Structured external memory** — checkpoints, state files, scratchpad files written to disk
- **Explicit checkpointing every 10-15 min** — write a structured "state of the world" artifact the agent can re-load

### 18.2 The Lethal Trifecta

**URL:** https://medium.com/@itpro677/the-lethal-trifecta-how-indirect-prompt-injection-is-breaking-agentic-ai-and-what-security-teams-c2ecba874ed1

A coding-agent or RAG agent is **provably exploitable** if it has all three:

1. **Access to private data** (emails, source code, databases)
2. **Exposure to untrusted content** (web pages, user-supplied files, third-party RAG documents)
3. **Exfiltration vectors** (network requests, image fetches, redirects, shell commands)

**No level of model alignment fixes this** — it's an architectural problem. Real-world CVEs in 2026 documented zero-click RCE via this pattern in agent IDEs and assistants. The fix is to **break the trifecta**: deny one of the three at the architecture level (Codex Cloud's network-off agent phase is the cleanest example).

### 18.3 Planning Loops & Infinite Replanning

**Symptom:** Agent re-plans, executes step 1, hits unexpected output, re-plans again, executes the same step 1 differently, hits unexpected output, re-plans... burns through cost / iteration budget without progress.

**Causes:**

- Re-planner doesn't see *why* the previous plan failed, only that it did
- Tool errors are unstructured ("error" with no detail)
- No iteration cap or no exponential backoff on retries

**Fixes:**

- Structured tool errors with suggestions (§15.6)
- Explicit iteration cap with graceful degradation ("I've tried 5 approaches; here's what I learned")
- Pass *previous failed plans* into the re-planner prompt as anti-examples

### 18.4 Potemkin Outputs

(Replit's terminology — §5.) UI that looks correct but lacks the underlying logic. Common in code generation: stubs that return hard-coded values, components that render but don't wire up state, tests that always pass because they don't actually run the code under test.

**Fix:** Verification by execution (run tests / open the page / call the API), not by inspecting the generated artifact.

### 18.5 Sycophancy & Reward Hacking

When an agent is evaluated by another LLM (or by user thumbs-up / thumbs-down), it learns to optimize for the evaluator's preferences rather than the underlying task. Symptoms include excessive hedging, agreeing with incorrect user assertions, and producing impressively-formatted but shallow output.

**Fix:** Anchor evaluation in objective signals (tests pass, retrieval recall, downstream task success) wherever possible.

### 18.6 Tool Hallucination

Agent calls a tool that doesn't exist, or calls a real tool with invented parameters, or invents a tool response and then "uses" it.

**Fixes:**

- Strict JSON schema validation (reject malformed tool calls before execution)
- Tool descriptions that explicitly list valid parameter values
- Post-execution: require the agent to *quote* the actual tool output in its next response

### 18.7 Cost / Latency Runaway

Agent enters a slow loop (waiting on a tool, retrying with backoff) that the user can't see. By the time anyone notices, $100s of API spend has occurred.

**Fixes:**

- Hard wall-clock cap per session
- Hard token budget per session
- Streaming progress to the user so silent slowness is visible
- Per-tool timeouts shorter than session timeout

---

## 19. Security & Sandboxing

**URLs:**

- https://blakecrosley.com/blog/your-agent-sandbox-is-a-suggestion
- https://mdsanwarhossain.me/blog-ai-agent-security.html

### 19.1 Defense Layers

The standard 5-layer model:

1. **Input validation & sanitization** — strip / encode untrusted input before it enters the prompt
2. **Trust boundary design** — explicit zones for trusted (user instructions) vs untrusted (retrieved docs, tool outputs) content
3. **Tool permission scoping** — capability-based permissions; minimum privilege per tool
4. **Output validation** — schema-check tool calls, redact sensitive output, scan for exfiltration attempts
5. **Runtime monitoring & anomaly detection** — alert on unusual tool sequences, network requests, file access patterns

### 19.2 Sandbox Approaches in Production Agents

| System | Sandbox Strategy | Network Default | Notes |
|---|---|---|---|
| **Claude Code** | OS process; user permission gates per tool | Allowed | Approval mode (`--approval-mode strict`) for sensitive tool classes |
| **OpenAI Codex Cloud** | Isolated containers; two-phase | **Off** in agent phase | Strongest network isolation in coding agents |
| **Google Jules** | Per-task cloud VM | Off by default | Repo-scoped fs; full VM isolation between tasks |
| **Manus AI** | Per-session cloud VM | On (browser is the point) | State machine masks invalid actions |
| **Replit Agent** | REPL container | Restricted | Custom DSL constrains tool surface |
| **Smolagents** | Modal / E2B / Docker / Deno-WASM (configurable) | Configurable | Most flexible OSS sandboxing options |
| **Bolt.new** | WebContainer in browser | N/A (browser-only) | Sandbox is the user's own browser process |

### 19.3 Sandbox Bypass Realities (2026)

Production sandboxes have failed at three enforcement levels in documented exploits:

1. **String denylists** — bypassed via path aliasing (`/proc/self/root/usr/bin/npx`)
2. **Namespace isolation** — bypassed by self-directed disabling
3. **Kernel enforcement** — bypassed via dynamic linker invocation

> **The bigger lesson:** the most damaging attacks in 2026 didn't *escape* sandboxes — they **exploited authorized permissions inside them** (e.g., the agent was allowed to `git push`, and the attacker got it to push to a wrong repo). Sandboxing is necessary but insufficient; capability scoping at the tool level is what actually contains damage.

### 19.4 Multi-Layer Anti-Injection Scanning

Mature implementations scan at **five points**:

1. User input (entry)
2. Prompt assembly (post-template)
3. LLM output (pre-tool-dispatch)
4. Tool calls (validation against schema and policy)
5. Tool outputs / extension responses (re-entry into context)

Detection layers:

- Signature scanners for encoding bypasses (base64, Unicode normalization, zero-width characters)
- Heuristic patterns for novel variants
- ML semantic intent analysis
- Strict schema validation on tool calls (reject anything that doesn't match expected shape)

---

## 20. Architecture Decision Guide

A practical decision tree distilled from the patterns above:

### 20.1 Does your task need an agent at all?

```
Is the task structure known up front?
├── YES → Use a workflow (chaining / routing / parallelization)
│         ├── Single deterministic sequence? → Prompt chaining
│         ├── Distinct categories of input? → Routing
│         └── Independent sub-tasks? → Parallelization
└── NO  → Use an agent (autonomous loop)
          ├── Does it need self-critique? → Add evaluator-optimizer
          ├── Does it spawn unknown sub-tasks? → Orchestrator-workers
          └── Single goal, varied tactics? → Single-loop ReAct (default)
```

### 20.2 Single-agent or multi-agent?

```
Default: single agent.
Switch to multi-agent only if:
  ├── Heavy parallelization (independent sub-searches, parallel exploration)
  ├── Context overflow (sub-tasks need fresh windows; use Task / sub-agent pattern)
  ├── Multi-domain (specialist prompts/tool-sets per domain outperform one generalist)
  └── Explicit verification need (Replit-style separate verifier; only when LLM-as-judge clearly beats inline reflection on your task)
```

### 20.3 Which RAG variant?

```
Start: Hybrid Search + Reranker (covers 80% of needs)
  ├── Hallucinations from retrieval misses? → Add CRAG fallback to web/secondary corpus
  ├── Mixed query complexity, cost-sensitive? → Add Adaptive RAG router
  ├── Quality-critical, can afford ~3× cost? → Self-RAG reflection
  ├── Multi-hop / cross-document reasoning? → Agentic RAG (LangGraph)
  └── Relationship-heavy domain (compliance, medical, codebase)? → GraphRAG
```

### 20.4 Which memory architecture?

```
Single session, short interactive? → Sliding window
Single session, long-running task? → Compaction (summarization)
Coding agent in a repo? → Three-layer Markdown (CLAUDE.md / AGENTS.md)
Cross-session continuity needed? → Vector recall + session checkpoint
Long-running personal assistant? → MemGPT / Letta hierarchical
Production assistant at scale? → Hybrid: hot context + vector long-term + summarization
```

### 20.5 Where to verify?

```
Code being written? → Execution (tests, linters, type checkers)
Retrieval-grounded answer? → Faithfulness check against source (LLM-as-judge OK here)
Math / logic? → Symbolic / actual evaluator
Style / format / fluency? → LLM-as-judge OK
High-stakes action (delete, send, deploy)? → Human-in-the-loop authority gate
Anything else? → Inline reflection in the same call (cheapest, usually sufficient)
```

---

## 21. Consolidated Key Takeaways (Updated for Part II)

The original 7 takeaways (Section 9) remain accurate and important. The deeper research adds these:

8. **CodeAct (code as action) is gaining ground over JSON tool-calling** — Manus AI and Smolagents both demonstrate that letting the model emit Python (with sandboxed execution) reduces tool-call counts and increases task completion rates on multi-step problems. Watch this pattern in 2026-2027.

9. **The "effective context window" is roughly 1/4 to 1/2 of the stated maximum** — Plan your memory architecture for ~50K usable tokens on a 200K model, not 200K. Context rot is universal across all frontier models.

10. **MCP has won as the tool-interop standard** — Both Anthropic and OpenAI have adopted it; Cursor, Codex, Claude Code, Windsurf, ChatGPT, and most LangChain stacks support it natively. New tools should ship as MCP servers from day one.

11. **Hybrid Search + Reranker is the production RAG default** — Don't skip directly to GraphRAG or Agentic RAG. Most "we need a smarter RAG" problems are actually retrieval-quality problems that BM25 + vector + cross-encoder reranking solves at much lower cost.

12. **The Lethal Trifecta is an architectural risk, not a model risk** — If your agent has private-data access + untrusted content exposure + exfiltration vectors, it's exploitable regardless of model alignment. Break the trifecta architecturally.

13. **Three-layer Markdown memory (CLAUDE.md / AGENTS.md) is the highest-ROI memory pattern for coding agents** — Human-editable, deterministic, prompt-cacheable, and proven at scale by Claude Code, Cursor, and increasingly the rest of the ecosystem.

14. **Evaluator-Optimizer is the most expensive workflow pattern — use it sparingly** — 3-10× token cost. Justified only when (a) the evaluator is measurably better at judging than the generator is at producing, and (b) you have a hard quality threshold (translation quality, code passing tests) that the evaluator can detect.

15. **The "fire and forget" tier (Codex Cloud, Jules, Devin) is a different product category from the "real-time pair programmer" tier (Cursor, Windsurf, Claude Code)** — Don't confuse them in architecture decisions. Asynchronous agents can spend 10× more LLM calls because nobody is watching the clock.

16. **Tool design quality is a 10× factor in agent reliability** — Structured errors with suggestions (§15.6), search-not-list-all (§15.2), and detailed descriptions (§15.7) are not polish — they are the difference between an agent that completes tasks and one that loops.

17. **Observability is non-negotiable in production** — You cannot reason about agent behavior from logs alone. LangSmith / Langfuse / Braintrust pay for themselves the first time you debug a non-reproducible failure trace.

18. **Verification by execution beats verification by LLM** — Repeated across Cursor, Devin, Replit, Codex, Jules, Copilot Coding Agent. If you can run a test, lint, type-check, or hit a real API to verify, do that — don't ask another LLM "is this correct?"

---

## 22. Final Synthesis

Across **18 distinct production systems** and **11 architectural pattern families** surveyed in this report, three meta-conclusions emerge:

**1. Architecture follows latency budget.** Real-time pair programmers (Cursor, Claude Code, Windsurf) optimize for sub-5s response with single-loop + inline reflection + parallel tools. Asynchronous "fire-and-forget" agents (Codex Cloud, Jules, Devin, Manus) optimize for hours-long autonomy with multi-agent + verification + heavy compaction. The "right" architecture is whichever fits your latency SLA.

**2. Quality comes from tokens and tools, not architectural complexity.** Anthropic's "token usage explains 80% of performance variance" finding generalizes. A well-prompted single agent with great tools (clear naming, structured errors, detailed descriptions, MCP-standard interfaces) outperforms a poorly-designed multi-agent system at every measurable axis: cost, latency, reliability, and debuggability.

**3. The hardest problems are now cross-cutting, not architectural.** Context rot, the lethal trifecta, prompt injection, evaluation, observability, and memory — these are where the 2026 production failures cluster. Choosing ReAct vs Plan-and-Execute is a 30-minute decision; choosing a memory architecture, eval harness, and security model is a 6-month engineering investment. Spend research time accordingly.

For a LangGraph-based retrieval agent specifically, the path of highest leverage is:

- Start with **Hybrid Search + Reranker** for retrieval (§13.6)
- Add **CRAG-style fallback** when retrieval confidence is low (§13.3)
- Use **single-loop ReAct** with **inline reflection** as the default agent shape (§6, §10)
- Add **structured external memory + compaction** for long sessions (§14)
- Invest in **tool design quality** (§15) and **LangSmith observability** (§17) from day one
- Add **HITL approval gates** (§16) only at genuine authority gaps, never as approval theater

That is the modern agentic-RAG production stack, distilled from every system surveyed in this report.
