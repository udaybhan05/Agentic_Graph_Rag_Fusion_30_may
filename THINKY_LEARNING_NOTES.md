# Thinky (Retrieval Agent) — Mentorship Learning Notes

> Your personal, living reference for mastering this repository.
> Every lesson, explanation, diagram, test question, and answer is captured here.
> Read it top-to-bottom to relive the whole course.

---

## How this course works

- We go **one module at a time**, from absolute basics to expert.
- Each module ends with a **test**. You must pass before unlocking the next.
- This file is updated after every lesson so you always have the full record.

### Calibration (your profile)

| Question | Your answer |
|---|---|
| Python / backend comfort | Comfortable with Python, new to AI/LLM systems |
| LLM / RAG / agents knowledge | Working knowledge (embeddings, vector DBs, tool-calling) |
| Preferred pace | Go deep — long explanations, lots of detail |

### Learning roadmap

| # | Module | What you'll master | Status |
|---|---|---|---|
| 0 | Foundations | What an LLM, RAG, and "agent" actually are | ✅ Passed (4/4) |
| 1 | The big picture | What Thinky does, end-to-end | ✅ Passed (5/5) |
| 2 | LangGraph basics | State, nodes, edges, reducers | ✅ Taught in full detail — test pending |
| 3 | The request journey | gate → agent → tools → reflect → finalize → judge | 🔒 Locked (after Module 2 test) |
| 4 | Retrieval & fusion | Vector vs graph search, and RRF | 🔒 Locked |
| 5 | The tool layer | How the agent "does things" | 🔒 Locked |
| 6 | The 4 LLM brains | gate / agent / direct / judge models | 🔒 Locked |
| 7 | Memory & context | checkpointer, cross-session memory, distillation | 🔒 Locked |
| 8 | Streaming to the UI | AG-UI / CopilotKit | 🔒 Locked |
| 9 | Observability | Phoenix tracing | 🔒 Locked |
| 10 | Evaluation | How we measure quality | 🔒 Locked |
| 11 | Config & ops | The 5 YAML files, Docker, Make | 🔒 Locked |

---

## What this repository is (one-paragraph mental model)

Imagine a *smart librarian*: you ask a question, and instead of blindly handing you a
book, they (1) decide if your question even needs the library, (2) search multiple
catalogs, (3) read the best results, (4) write a clean answer, and (5) double-check they
didn't make anything up.

**Thinky = that smart librarian in software.** Formally it's a *production agentic RAG
service*: an LLM-driven agent (a ReAct loop) wrapped in an orchestration graph that adds
a cheap gate, an iteration budget, retrieval tools, memory, a parallel judge, and full
observability — so it is safe and debuggable in production.

---

# Module 0 — Foundations: from "plain RAG" to "agentic RAG"

### 0.1 Plain RAG (the classic pipeline)

A straight line, single fixed pass:

```
query → embed → vector search → stuff top-k chunks into prompt → LLM → answer
```

Retrieval *always* happens, *always* uses the same method (vector search), and the LLM
gets *one* shot at the handed-over context. Great for "find me the paragraph that
answers this."

### 0.2 Where plain RAG breaks

Plain RAG is dumb about its own process:

1. **"Hey, thanks!"** → still runs a vector search. Wasteful.
2. **"Which EU customers spent over €10k last quarter?"** → a **SQL/aggregation**
   question; vector search returns garbage.
3. **"How is Acme Corp connected to our legal team?"** → a **graph/relationship**
   question; you want Neo4j, not a vector DB.
4. **"Compare our refund policy with a competitor's, then summarize."** → needs **two
   retrievals + reasoning**, not one.

Plain RAG cannot *decide*, *choose a tool*, *retrieve twice*, *skip retrieval*, or
*check its own work*.

### 0.3 Agentic RAG (what this repo is)

Put an LLM **in the driver's seat** of the retrieval process. Give it:

- A set of **tools** (vector search, graph search, SQL, web search, calculator, …), each
  described in plain language.
- The ability to **decide** every turn: need a tool? which? what args? or answer now?
- The ability to **loop**: call tools → look at results → maybe call more → … → answer.

The loop has a name to burn into memory: **ReAct = Reason + Act**.

```
Reason:  "This is a graph question, I'll use graph_search."
Act:     calls graph_search(query=...)
Observe: gets back the results
Reason:  "Good, but I also need their spend, let me hit SQL."
Act:     calls sql_retrieval(...)
Observe: gets rows
Reason:  "Now I have enough."
Act:     writes the final answer
```

Reason→Act→Observe→Reason is the **heartbeat of every agent**, and of Thinky.

### 0.4 How "tool calling" works (mechanically)

Modern LLMs get a list of tool schemas (name + description + JSON params). Instead of
text, the model can reply with a **structured request**: *call `sql_retrieval` with
`{query: "..."}`*. Your code runs that function and feeds the result back; the model
continues. **Tool calling is the steering wheel that turns a text predictor into an
agent.**

### 0.5 The extra idea this repo adds: *orchestration*

A naïve agent is "LLM + a while-loop." Production needs control:

- A **cheap gate** to discard greetings before spending money on the big model.
- A **budget** so the agent can't loop forever (cost + latency).
- A **judge** that independently checks grounding (did the answer come from the
  evidence, or was it hallucinated?).
- **Memory** across turns and sessions.
- **Tracing** to debug what the agent did.

The wiring framework for all this control flow is **LangGraph** (Module 2).

### ✅ Module 0 Test — Foundations (you scored 4/4)

| # | Question | Correct answer |
|---|---|---|
| Q1 | Biggest capability agentic RAG has over plain RAG? | **The LLM itself decides whether/what/how to retrieve, and can loop** |
| Q2 | What is the "Observe" step in ReAct? | **The model reading the results returned by the tool it just called** |
| Q3 | "Which EU customers spent over €10k?" — why poor fit + what to do? | **It's a structured/aggregation question — the agent should pick a SQL tool** |
| Q4 | How does an LLM "call a tool" mechanically? | **Returns a structured request (name + JSON args); your code runs it and feeds the result back** |

---

# Module 1 — The big picture: Thinky's request journey

### 1.1 Two front doors (entry points)

| Endpoint | Style | Used by |
|---|---|---|
| `POST /api/internal/query` | REST, one JSON response | backend-to-backend, scripts, tests |
| `POST /copilot` | **SSE streaming** (AG-UI protocol) | the chat UI (CopilotKit frontend) |

Both lead into the **same compiled LangGraph graph**. Only the delivery differs (one blob
vs. a live token stream).

### 1.2 The 7 nodes (the workers)

Real function names from `graph/retrieval_graph.py` (lines 390–396):

| Node | LLM call? | Job |
|---|---|---|
| `slash_dispatch` | ❌ No | Deterministic. Detects a slash-command like `/create-deck`. If it matches a known skill, **skips the agent's tool-picking** and jumps to `tools`. Else passes through. |
| `conversational_gate` | ✅ cheap | Classifies turn: *substantive* (→ agent) vs *greeting* (→ direct_response). Keeps the expensive model off the wire for chit-chat. |
| `agent` | ✅ expensive | The ReAct brain. Emits **tool calls** or the **final answer**. |
| `tools` | ❌ (runs tools) | Executes tools **in parallel**, caps/dedupes results. |
| `reflect` | ❌ No | Deterministic checkpoint between rounds: summarizes results + enforces budget. |
| `direct_response` | ✅ cheap | Plain completion for greetings or tool-less requests. |
| `finalize` | ❌ No | Packages answer + metadata, writes trace attributes, dispatches the judge. |
| `judge` *(off-path)* | ✅ separate | Runs **concurrently** with finalize. Scores confidence + grounding. |

### 1.3 The routing logic (the switches — plain Python, no LLM)

**`route_entry`** (line 88) — first switch:

```python
tools = state.get("tools", [])
if not tools:
    return "direct_response"   # caller opted out of retrieval entirely
return "slash_dispatch"
```

> **Gotcha:** if the client sends no `tools` in the request body, **no retrieval ever
> happens** — it goes straight to `direct_response`.

**`should_continue`** (line 280) — the heart of the ReAct loop, after every `agent` turn:

- agent emitted `tool_calls` **and** under budget → `tools`
- otherwise → `finalize`

### 1.4 The execution paths

**Path 1 — common knowledge query:**
```
START → slash_dispatch → conversational_gate → agent
        → (tools → reflect → agent)*   ← ReAct loop, up to budget
        → finalize → END
```

**Path 2 — greeting with tools available:**
```
START → slash_dispatch → conversational_gate → direct_response → finalize → END
```

**Path 3 — caller sent zero tools:**
```
START → direct_response → finalize → END
```

**Path 4 — slash-command shortcut:**
```
START → slash_dispatch → agent → tools → reflect → agent → finalize → END
        (gate skipped; slash command already declared intent)
```

### 1.5 The guardrails

1. **Iteration budget** — `MAX_TOOL_ITERATIONS` (default 3). `_count_productive_rounds`
   (line 185) counts only *productive* rounds; reasoning-only tools like
   `analyze_and_plan` and Thinky skills are **"zero-cost"** (`_is_zero_cost_tool`,
   line 157) and don't burn the budget.
2. **Retry policies** — `agent`/`gate`/`direct_response` use `LLM_RETRY_POLICY`; `tools`
   use `RETRIEVAL_RETRY_POLICY` (lines 391–393).
3. **Short-circuits** — `request_clarification` jumps straight to `finalize`
   (`_TERMINAL_TOOLS`, line 216); a single skill `504` hard-stops the loop
   (`_recent_thinky_skill_failed`, line 243).

> **Key insight:** LLM nodes do the *thinking*; plain-Python routers do the *control
> flow*. That separation is what makes the system debuggable and safe.

### Visual: the real graph (color-coded)

```mermaid
flowchart TD
    START([START]) -->|route_entry| RE{tools in request?}
    RE -->|no tools| DIRECT[direct_response<br/>cheap LLM]
    RE -->|tools present| SLASH[slash_dispatch<br/>NO LLM - deterministic]

    SLASH -->|slash matches a skill| AGENT[agent<br/>expensive LLM - ReAct brain]
    SLASH -->|no match / unknown| GATE{conversational_gate<br/>cheap LLM classifier}
    SLASH -.->|defensive, rare| DIRECT

    GATE -->|substantive| AGENT
    GATE -->|greeting / thanks| DIRECT

    AGENT -->|should_continue| SC{tool_calls?<br/>under budget?}
    SC -->|yes| TOOLS[tools<br/>NO LLM - parallel execution]
    SC -->|no / budget hit| FIN[finalize<br/>NO LLM - package + meta]

    TOOLS -->|route_after_tools| RAT{terminal-only batch?}
    RAT -->|substantive results| REFLECT[reflect<br/>NO LLM - summarize + budget]
    RAT -->|terminal e.g. request_clarification| FIN

    REFLECT --> AGENT

    DIRECT --> FIN
    FIN --> ENDN([END])

    FIN -.dispatch parallel.-> JUDGE[judge<br/>separate LLM - off-path]
    JUDGE -.verdict.-> FIN

    classDef llm fill:#1e40af,color:#fff,stroke:#1e3a8a
    classDef cheap fill:#0f766e,color:#fff,stroke:#134e4a
    classDef det fill:#b45309,color:#fff,stroke:#92400e
    classDef judge fill:#374151,color:#fff,stroke:#1f2937,stroke-dasharray:4 3
    classDef router fill:#fef3c7,stroke:#d97706,color:#78350f

    class AGENT llm
    class GATE,DIRECT cheap
    class SLASH,TOOLS,REFLECT,FIN det
    class JUDGE judge
    class RE,SC,RAT router
```

Legend: **blue** = expensive LLM · **teal** = cheap LLM · **orange** = deterministic (no
LLM) · **yellow diamonds** = router functions · **dashed grey** = off-path parallel judge.

### ✅ Module 1 Test — The Big Picture (you scored 5/5)

| # | Question | Correct answer |
|---|---|---|
| Q1 | Client sends empty `tools` array — what happens? | **`route_entry` → `direct_response`; no gate, no retrieval ever** |
| Q2 | Which nodes make NO LLM call? | **`tools`, `reflect`, `slash_dispatch`, `finalize` (the deterministic ones)** |
| Q3 | 3 rounds of only `analyze_and_plan` — budget hit? | **No — it's a zero-cost tool; those rounds don't count** |
| Q4 | Why does the judge run off-path (parallel)? | **To avoid adding its latency to the user-visible response time** |
| Q5 | Purpose of `slash_dispatch` in front of the gate? | **Detect FE slash-commands and skip the agent's tool-picking when one matches a known skill** |

---

# Module 2 — LangGraph, from the ground up (detailed)

### 2.0 Why does LangGraph exist?

An agent is a **loop**: LLM reasons → calls a tool → sees the result → reasons again.
The naïve version is a Python `while` loop:

```python
while True:
    response = llm(messages)
    if response.tool_calls:
        results = run_tools(response.tool_calls)
        messages += results
    else:
        return response  # final answer
```

Fine for a toy. But **production** needs: stop after N rounds, persist the conversation,
retry failed LLM calls with backoff, run a grader in parallel, stream partial output,
and produce a debuggable trace. Bolting all that onto a `while` loop = spaghetti.

**LangGraph's pitch:** stop writing control flow as imperative code. *Describe the app as
a graph* — nodes (boxes) connected by edges (arrows) sharing one state object. LangGraph
runs it for you and gives persistence, streaming, retries, parallelism, and observability
**for free**. It is a **state machine engine for LLM apps**.

### 2.1 The mental model (memorize)

```
        ┌─────────────── STATE (one shared data object) ───────────────┐
   [ NODE A ] ──edge──▶ [ NODE B ] ──edge──▶ [ NODE C ]
        ▲                                        │
        └─────────────── edge (a loop) ◀─────────┘
```

- **State** = the single data object every node reads/writes ("shared clipboard").
- **Nodes** = functions that do work and return *changes* to the state.
- **Edges** = arrows deciding which node runs next.

That's the whole thing.

### 2.2 Concept 1 — State (shared clipboard)

Defined as a `TypedDict` schema (`RetrievalState`):

```python
class RetrievalState(TypedDict):
    query: str
    messages: Annotated[list[BaseMessage], add_messages]
    errors: Annotated[list[str], accumulate_errors]
    tool_rounds: Annotated[int, increment_tool_rounds]
    # ... ~20 fields
```

Beginner truths:
1. **It's a plain dict at runtime** — `state["query"]` gives the value. TypedDict is just
   for editor/type-checker hints.
2. **Shared + persistent for the whole run** — Node A writes it, Node F reads it. The
   *only* way nodes communicate.
3. `Annotated[type, fn]` — first part is the real type, second is a "merge rule" (reducer,
   §2.4).

### 2.3 Concept 2 — Nodes (worker functions)

Contract: **input = current state, output = a dict of ONLY the fields it changes** (a
"delta"). Real node from the repo — note the signature and the return:

```python
async def reflect_node(state: RetrievalState) -> dict:
    ...
    if not tool_summaries:
        return {}                              # change nothing
    return {"messages": [SystemMessage(...)]}  # delta: only 'messages'
```

Four rules:
1. Signature `def my_node(state) -> dict` (may be `async`).
2. Read anything: `state.get("messages", [])`.
3. Return only deltas — `reflect` only returns `messages`, nothing else.
4. Return `{}` to change nothing.

> **Trap #1:** Don't `state["messages"].append(x)`. Return a delta; LangGraph applies it.

### 2.4 Concept 3 — Reducers (HOW deltas merge) ← the heart

When a node returns `{"messages": [m]}` and state already had 8 messages: replace with 1,
or append to 9? The **reducer** (2nd item in `Annotated`) decides.

- **No reducer → OVERWRITE** (new replaces old). e.g. `query: str`.
- **Reducer present → `reducer(old, new)`**. e.g. `messages: Annotated[..., add_messages]`
  → appends (dedupe by id). This is **why the conversation grows** instead of resetting.

Repo reducers (tiny):

```python
def accumulate_errors(current, new): return current + new       # pile up
def increment_tool_rounds(current, new): return (current or 0) + new  # sum
def accumulate_latency(current, new): return (current or 0) + new     # sum
```

Hand-traced merge — state `errors=["kb timeout"], tool_rounds=1`; node returns
`{"errors":["llm 500"], "tool_rounds":1}`:
- `errors` → `accumulate_errors(["kb timeout"],["llm 500"])` = `["kb timeout","llm 500"]`
- `tool_rounds` → `increment_tool_rounds(1,1)` = `2`

Without a reducer, `errors` would become just `["llm 500"]` (old lost). Reducers are the
deterministic rule for combining writes (incl. parallel nodes), like git merging edits.

> **Mantra:** *No `Annotated` = overwrite. `Annotated[T, fn]` = `fn(old, new)`.*

### 2.5 Concept 4 — Edges (which node runs next)

**(a) Static** — always X→Y: `graph.add_edge("reflect", "agent")`.

**(b) Conditional** — ask a router fn: `graph.add_conditional_edges("agent", should_continue)`.
The router is plain Python (no LLM) returning the **next node's name as a string**:

```python
def should_continue(state) -> Literal["tools", "finalize"]:
    if state["messages"][-1].tool_calls and under_budget:
        return "tools"      # spins the loop
    return "finalize"        # stops the loop
```

The returned string MUST match a registered node name (or `END`).

**(c) `START` / `END`** — built-in entry & exit. `add_conditional_edges(START, route_entry)`
chooses the first node; `add_edge("finalize", END)` ends the run.

### 2.6 Concept 5 — `Command` routing (modern shortcut)

A node can **update state AND choose the next node** at once by returning a `Command`:

```python
def conversational_gate_node(state) -> Command:
    if classify(state["query"]) == "greeting":
        return Command(goto="direct_response", update={"gate_classification": "conversational"})
    return Command(goto="agent", update={"gate_classification": "substantive"})
```

This is why `conversational_gate` and `slash_dispatch` have **no static out-edges** — they
self-steer. (That was Module-2 quiz Q5.)

> Use a conditional edge when routing logic is *separate* from the node's work
> (`should_continue`). Use `Command` when the node *already computed* the deciding value
> (the gate). Both are used in this repo.

### 2.7 Concept 6 — Building the graph (`StateGraph` API)

```python
graph = StateGraph(RetrievalState, context_schema=AppContext, output_schema=PublicState)

graph.add_node("agent", agent_node, retry_policy=LLM_RETRY_POLICY)   # name + fn (+retry)
graph.add_node("reflect", reflect_node)
# ... 7 nodes total

graph.add_conditional_edges(START, route_entry)        # entry router
graph.add_conditional_edges("agent", should_continue)  # loop decision
graph.add_edge("reflect", "agent")                     # static
graph.add_edge("finalize", END)
```

Production touches:
- `retry_policy=...` → LangGraph **auto-retries** that node on transient errors (free).
- `Command`-routing nodes appear in `add_node` but have **no** `add_edge` out.

### 2.8 Concept 7 — Compile + run

Builder = blueprint. `.compile()` = runnable object.

```python
app = graph.compile(checkpointer=cp, store=store)

result = await app.ainvoke(initial_state, config=..., context=...)        # run to completion
async for snap in app.astream(initial_state, ..., stream_mode="values"):  # stream snapshots
    push_to_frontend(snap)
```

`ainvoke`/`astream` = async (the `a`). Repo is fully async (FastAPI + HTTPX).

### 2.9 Concept 8 — `checkpointer` (memory across turns)

Saves the whole state after each step, keyed by **`thread_id`**:

```python
config = {"configurable": {"thread_id": "conversation-123"}}
await app.ainvoke(state, config=config)
```

Same `thread_id` next turn → LangGraph **loads** prior state first → conversation memory,
for free. Repo swaps backend via `CHECKPOINTER__BACKEND` = `memory`/`sqlite`/`postgres`
with **no node changes**.

### 2.10 Concept 9 — `store` (cross-session memory)

Checkpointer = *one conversation* (one `thread_id`). **Store** = facts that outlive any
conversation (e.g. "user prefers euros"). Different object, different scope. (Module 7.)

### 2.11 Concept 10 — `context_schema` (dependency injection)

Live objects (HTTP/LLM clients) do NOT go in state (state is serialized + saved). Inject
them as **context**:

```python
@dataclass(frozen=True, slots=True)
class AppContext:
    kb_client: KnowledgeBaseClient
    llm_generator: LLMGenerator
    user_id: str = ""

# pass at runtime:
await app.ainvoke(state, context=AppContext(kb_client=..., llm_generator=...))

# node receives it typed:
async def my_node(state, runtime: Runtime[AppContext]) -> dict:
    res = await runtime.context.kb_client.search(...)
    return {"messages": [...]}
```

> **State** = serializable data (checkpointed/streamed). **Context** = live objects
> (clients) that must NOT be saved. Two clean buckets.

### 2.12 Concept 11 — `output_schema` (public filter)

Full `RetrievalState` has ~20 fields incl. private scratch (`_cost_entries`). Compiling
with `output_schema=PublicState` (only `query`, `messages`, `errors`, `execution_meta`,
`suggested_followups`) makes LangGraph **auto-strip** everything else from emitted output.
One declaration = the whole client contract.

### 2.13 A tiny complete graph you could run

```python
from typing import TypedDict, Annotated, Literal
from langgraph.graph import StateGraph, START, END

def add(old: int, new: int) -> int:
    return old + new

class State(TypedDict):
    count: Annotated[int, add]   # reducer → sums
    done: bool                    # no reducer → overwrite

def increment(state: State) -> dict:
    return {"count": 1}           # reducer turns this into old+1

def check(state: State) -> dict:
    return {"done": state["count"] >= 3}

def keep_going(state: State) -> Literal["increment", "__end__"]:
    return END if state["done"] else "increment"

g = StateGraph(State)
g.add_node("increment", increment)
g.add_node("check", check)
g.add_edge(START, "increment")
g.add_edge("increment", "check")
g.add_conditional_edges("check", keep_going)

app = g.compile()
print(app.invoke({"count": 0, "done": False}))   # → {"count": 3, "done": True}
```

This IS a miniature ReAct loop: `increment` ≈ agent tool call, `check` ≈
reflect/should_continue, conditional edge ≈ loop-or-finish.

### 2.14 Mapping back to Thinky

| LangGraph concept | In Thinky |
|---|---|
| State | `RetrievalState` (`messages`, `query`, `errors`, `tool_rounds`, …) |
| `add_messages` reducer | Why the conversation grows across nodes & turns |
| Custom reducers | `accumulate_errors`, `increment_tool_rounds` |
| Nodes | `slash_dispatch`, `gate`, `agent`, `tools`, `reflect`, `direct_response`, `finalize` |
| Static edge | `reflect → agent`, `finalize → END` |
| Conditional edge | `should_continue`, `route_entry`, `route_after_tools` |
| `Command` routing | `gate` and `slash_dispatch` self-steering |
| `retry_policy` | Auto-retry on LLM/retrieval nodes |
| `checkpointer` + `thread_id` | Conversation memory (memory/sqlite/postgres) |
| `store` | Cross-session user preferences |
| `context_schema=AppContext` | Injecting `kb_client` / `llm_generator` |
| `output_schema=PublicState` | Filtering what the UI sees |

### 2.15 Beginner gotchas

1. Mutating state in place instead of returning a delta. Always `return {...}`.
2. Forgetting a reducer → list keeps resetting to length 1.
3. Router returns a string that isn't a node name → error. Must match a registered node or `END`.
4. Putting live objects (DB clients) in state → checkpointing breaks. Use **context**.
5. Confusing checkpointer (one conversation) with store (cross-session facts).

### Module 2 Test — (skipped; self-check answers recorded)

| # | Question | Correct answer + reason |
|---|---|---|
| Q1 | Return `{"errors": ["timeout"]}` onto `["x"]` → result? | **`["x", "timeout"]`** — `accumulate_errors` reducer (`current + new`) |
| Q2 | `query` has no reducer; two nodes write it → ? | **Last write wins** — default is overwrite |
| Q3 | What does `output_schema=PublicState` do? | **Filters which fields leave the graph**, hiding internals like `tools`, `_cost_entries` |
| Q4 | Mutate `messages` in place or return a delta? | **Return `{"messages": [new_msg]}`** — `add_messages` reducer appends it |
| Q5 | Gate has no static out-edge — how is next node chosen? | **The node returns `Command(goto=...)`** updating state + picking the next node |

### Second visual — the four paths

```mermaid
flowchart LR
    subgraph P1["Path 1 — knowledge query (common)"]
        direction LR
        A1([START]) --> A2[slash_dispatch] --> A3[gate] --> A4[agent] --> A5[tools] --> A6[reflect] -.loop.-> A4
        A4 --> A7[finalize] --> A8([END])
    end
    subgraph P2["Path 2 — greeting + tools available"]
        direction LR
        B1([START]) --> B2[slash_dispatch] --> B3[gate] --> B4[direct_response] --> B5[finalize] --> B6([END])
    end
    subgraph P3["Path 3 — zero tools sent"]
        direction LR
        C1([START]) --> C2[direct_response] --> C3[finalize] --> C4([END])
    end
    subgraph P4["Path 4 — slash-command shortcut"]
        direction LR
        D1([START]) --> D2[slash_dispatch] --> D3[agent] --> D4[tools] --> D5[reflect] --> D6[agent] --> D7[finalize] --> D8([END])
    end
```

- Path 1 has a **loop** (the ReAct cycle) — the only iterating path.
- Paths 2 & 3 are **straight shots** — cheap/fast (greetings / opt-out).
- Path 4 **skips the gate** — the slash command already declared intent.

---

_Last updated: after Module 2 full detailed re-teach (from-zero LangGraph). Test pending. This file grows with every lesson._
