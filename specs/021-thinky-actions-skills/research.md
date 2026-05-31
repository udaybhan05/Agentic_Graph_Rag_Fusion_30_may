# Phase 0 — Research & Design Decisions

Feature: `021-thinky-actions-skills`
Date: 2026-04-22

Eight decisions. Each one lists the decision, the rationale, and the alternatives considered. No `NEEDS CLARIFICATION` markers remain — every question was resolved via the upstream Q&A thread with the thinky-actions team and the targeted validation against the existing graph.

---

## R1. Slash-parsing location

**Decision**: Parse leading slash commands inside `route_entry` in [src/retrieval_agent/graph/retrieval_graph.py](../../../src/retrieval_agent/graph/retrieval_graph.py), **before** `conversational_gate` runs. On a match, set `state["skill_dispatch_request"] = {...}` and return the `"skill_dispatch"` routing literal; otherwise fall through to the existing three entry paths.

**Rationale**:
- The conversational gate (spec 020) runs a Haiku classifier that also emits a tool-lane (`LLM_ONLY` / `INTERNAL` / `HYBRID` / `EXTERNAL` / `UNDETERMINED`). If the gate sees `/create-deck about Q4 attrition`, it will try to lane-classify the trailing prose — there is no sensible lane for "user wants an artifact generator", and the downstream lane-alignment verifier ([tool_node](../../../src/retrieval_agent/graph/nodes/tool_node.py)) may emit spurious advisory messages.
- Parsing in `route_entry` keeps the gate's contract clean: the gate only sees turns it is supposed to classify.
- `route_entry` already keys on a small number of well-known state shapes; adding one more discriminator is a low-risk change.

**Alternatives considered**:
- **Parse inside `conversational_gate`**: rejected — forces the gate to understand slash syntax and violates its single-responsibility. Also leaves lane classification broken until the gate is taught to special-case.
- **Parse inside `agent_node`**: rejected — too late. The gate has already run (burning a Haiku call) and the agent's tool-selection loop is engaged; short-circuiting from here is awkward and forfeits the perf advantage of skipping the LLM entirely.

---

## R2. Case-2 graph shape (dedicated node vs synthesized tool call)

**Decision**: New `skill_dispatch` node at [src/retrieval_agent/graph/nodes/skill_dispatch.py](../../../src/retrieval_agent/graph/nodes/skill_dispatch.py). The node reads `state["skill_dispatch_request"]`, looks up the matching `BaseTool` from the catalog, invokes `_arun(**args)` directly, appends the resulting `ToolMessage` to state, sets `state["was_skill_dispatch"] = True`, and flows directly to `finalize`. No gate, no agent, no reflect.

**Rationale**:
- Cleanest separation: the node's job is "run this one tool and stop". No implicit looping, no LLM reasoning.
- Cheapest: zero LLM calls on this path (vs one for the gate + one for the agent's post-tool summarization in the alternatives).
- Predictable latency: the skill's own `expected_latency_ms` (15–25 s) dominates; no LLM variance on top.
- Easy to reason about in tests: the node's input is a deterministic dict; its output is a deterministic `ToolMessage`.

**Alternatives considered**:
- **Synthesize an AIMessage with pre-formed `tool_calls` and let the existing `tools → reflect → agent → finalize` loop run**: rejected — after `tool_node` runs the skill, the loop re-enters `agent_node` which calls the reasoning LLM to produce a "final text" that restates what the artifact is. This is an extra ~2 s and ~1 k tokens for no user-visible benefit. Also confuses the judge, which gates on `final_answer` presence.
- **Short-circuit inside `agent_node`**: rejected — muddies the agent's contract (which is "reason, decide, either call tools or produce final text") and makes that node's tests harder to write.

---

## R3. Tool factory strategy

**Decision**: For each `SkillDescriptor`, build a LangChain `BaseTool` subclass at runtime. The tool's `args_schema` is a Pydantic model created via `pydantic.create_model()` from the descriptor's `parameters` JSON Schema. `name = descriptor.id`, `description = descriptor.short_description`. `_arun` wraps `ThinkyActionsClient.execute_lra(...)`.

**Rationale**:
- Catalog content is driven by the remote service. New skills must not require LRA code changes; any build-time model generation defeats that.
- `pydantic.create_model()` handles the JSON Schema types we expect today (strings, numbers, enums, simple objects). Today's three skills all ship with `parameters: {"type": "object", "properties": {}, "required": []}` — trivial. Future skills will add real params; the factory handles them the day they appear in the catalog.
- LangChain's native tool-calling interoperates directly with Pydantic arg models — no adapter needed.

**Alternatives considered**:
- **Hand-rolled model per skill**: rejected — doesn't scale, requires LRA PRs for every new skill.
- **`datamodel-code-generator` at build time**: rejected — same scaling problem, plus forces a build step into a hot-reload dev loop.

---

## R4. Catalog refresh pattern

**Decision**: In-process cache in `core/thinky_catalog.py`, 5-minute TTL, refreshed by an asyncio background task started in FastAPI's lifespan. Mirrors the existing pattern in [src/retrieval_agent/core/instance_metadata.py](../../../src/retrieval_agent/core/instance_metadata.py). On refresh, the cache diff drives `BaseTool` create/delete/rebuild in the tool registry.

**Rationale**:
- The repo already has a proven pattern for exactly this shape (startup fetch + periodic refresh + graceful-degrade on failure). Copying it keeps the blast radius small and makes the PR easy to review.
- In-process cache is fine for the expected catalog size (< 100 skills) and request volume.
- Background refresh keeps the request path latency-free.

**Alternatives considered**:
- **APScheduler**: rejected — adds a dependency just to replicate a 5-line asyncio loop.
- **External cron sidecar**: rejected — operational overhead for a catalog that rarely changes, plus introduces a second source of truth.

---

## R5. Conversation history source (raw vs distilled)

**Decision**: Send the **distilled** conversation history (what the agent LLM sees) via `langchain_core.messages.utils.convert_to_openai_messages`. Cap at 20 messages or 100 KB, whichever comes first; truncate oldest first.

**Rationale**:
- The distilled view (hot + warm + cold summary from [src/retrieval_agent/graph/distillation.py](../../../src/retrieval_agent/graph/distillation.py)) is already tuned to fit a ~50 k token budget. Reusing it keeps the skill's view of the conversation consistent with the agent's, which matters for case 3 where the agent has just reasoned about the same context.
- Raw checkpointer history could be enormous (tens of thousands of tokens of tool results). Passing that to a skill that is about to run its own LLM is a recipe for timeouts and OpenAI context-window errors.
- The skill's prompt-construction logic does not need cold-summary fidelity — it needs "enough context to know what the user is asking for and what the agent has already found".

**Alternatives considered**:
- **Raw checkpointer history**: rejected — see context-size argument above.
- **Fresh summarization**: rejected — adds an LLM call on the request path for no gain over the already-computed distilled view.

---

## R6. Retry semantics

**Decision**: Reuse the existing `_request_with_retry` helper in [src/retrieval_agent/core/http_client.py](../../../src/retrieval_agent/core/http_client.py) with `max_5xx_retries=0`. One retry on `httpx.ConnectError` / `httpx.ConnectTimeout` (pre-flight only). Circuit-breaker body fragment `"circuit breaker is open"` in 503 → fail-fast. 4xx → permanent.

**Rationale**:
- AKB calls already use this helper. Using the same retry machinery for Thinky means one test surface, one log shape, one place to tune behaviour.
- `idempotent: false` on all current skills: retrying a 5xx could produce a second artifact and bill a second LLM-generation cycle. The spec-level contract is "fail loud and let the user or agent decide what to do".
- Pre-flight `ConnectError` / `ConnectTimeout` are genuinely safe to retry — no bytes left the client, nothing ran on the server. One retry with exponential backoff (0.5 · 2^n) matches the KB client.

**Alternatives considered**:
- **New retry helper with Thinky-specific logic**: rejected — no unique behaviour yet; revisit if future skills have `idempotent: true` and deserve different retry budgets.

---

## R7. Artifact URL rewrite location

**Decision**: Rewrite `artifact.url` from `/artifacts/{cid}/{file}` to `/api/thinky-artifacts/{cid}/{file}` inside the tool wrapper's `_arun`, **before** constructing the `ToolMessage`. The rewritten URL is what flows into `state.messages` and, transitively, to AG-UI / FE.

**Rationale**:
- Single choke-point: the wrapper is where the Thinky response meets LRA's graph, so it is the natural place to normalise external data. Every downstream consumer (tool_node, finalize, copilot AG-UI emitter, PublicState exposure) sees the already-rewritten URL with zero special-casing.
- Keeps `ThinkyActionsClient` pure — it returns the server's response as-is. The rewrite is an LRA-graph concern, not a client concern.

**Alternatives considered**:
- **Rewrite post-hoc in `tool_node`**: rejected — `tool_node` is generic, and adding a Thinky-aware URL mutator there couples a generic component to a specific integration.
- **Rewrite in the AG-UI event emitter**: rejected — too late. Anything that reads `state.messages` before emission (the judge, finalize's ExecutionMeta builder, checkpointer serialization) would see the pre-rewrite URL. That's a subtle correctness bug waiting to happen.

---

## R8. Failure envelope for the agent

**Decision**: On any non-success response, return a structured `ToolMessage` whose content is a JSON string like `{"status": "failure", "error": "human-readable message", "error_code": "upstream_4xx" | "upstream_5xx" | "network_preflight" | "circuit_breaker_open" | "timeout" | "unknown_skill"}`. Do **not** raise out of `_arun`.

**Rationale**:
- `ToolNode(handle_tool_errors=True)` catches exceptions and stuffs the string representation into a `ToolMessage`. That works but produces opaque messages the agent's next turn struggles to reason about ("Error: HTTPStatusError: 403 Forbidden").
- A structured envelope lets the agent say "Thinky is down, but I can still answer from retrieval" vs "the skill rejected the input, let me ask the user for more detail". Better UX, cheaper to debug from logs.
- Matches the pattern already used by other tools in the repo (`analyze_and_plan`, `request_clarification`) that return structured results.

**Alternatives considered**:
- **Raise from `_arun`, rely on `handle_tool_errors`**: rejected — opaque, couples error wording to LangChain's default formatting.
- **Swallow 5xx silently and log**: rejected — the agent needs visibility to apologise, try an alternative, or ask the user.

---

## Summary of deferrals

These were explicitly deferred out of scope by the spec and are **not** unresolved questions:

- OTel span stitching across LRA → Thinky Actions (Thinky has not wired Phoenix yet).
- `needs_input` interactive resumption (server does not emit; internal request model reserves `action_run_id` but does not send it).
- GBBE-side artifact proxy route (owned by GBBE team).

None of these block Phase 1 design, Phase 2 tasks, or implementation.
