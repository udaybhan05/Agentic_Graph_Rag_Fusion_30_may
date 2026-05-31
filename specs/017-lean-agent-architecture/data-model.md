# Data Model: Lean Agent Architecture

**Branch**: `017-lean-agent-architecture` | **Date**: 2026-03-18

## Entities

### Graph Node: Agent

The single LLM node for tool-using queries. Hosts intent classification, planning (via extended thinking), tool execution, iterative refinement, and pre-response review via its consolidated system prompt.

| Attribute | Type | Description |
|-----------|------|-------------|
| name | string | `agent` — the LangGraph node ID |
| model | string | `anthropic/claude-sonnet-4-6` (from `configs/generation.yaml`) |
| system_prompt_blocks | ordered list | `<tool_policy>`, `<parallel_tool_calling>`, `<conversational_grounding>`, `<ambiguity_handling>`, `<data_trust_hierarchy>`, `<retrieval_thinking_frameworks>`, `<follow_up_questions>`, `<output_discipline>`, `<reflection_checkpoints>`, `<temporal_context>`, `<final_answer_review>`, `<final_answer_format>` |
| extended_thinking | boolean | `true` — enables native reasoning |
| max_tool_rounds | integer | From `infra.yaml` (default 3) |
| retry_policy | object | Unchanged from current |

**Lifecycle**: Invoked as many times as needed within the ReAct loop per query. Shares state with `tools` and `reflect` nodes.

**Relationships**: Reads from `tools` node output; emits tool calls to `tools` node; emits final `AIMessage` with `<agent_metadata>` tag for `finalize` to parse.

---

### Graph Node: Direct Response

Fast Haiku path preserved for the tools-disabled user mode; bypasses the agent entirely.

| Attribute | Type | Description |
|-----------|------|-------------|
| name | string | `direct_response` |
| model | string | `anthropic/claude-haiku-4-5` (from `configs/generation.yaml`) |
| trigger_condition | string | `state['tools'] == []` (user explicitly disabled all tools) |

**Lifecycle**: Invoked once per query when routed to. No tool loop.

**Relationships**: Entry-point conditional routes here when `tools` is empty; emits final `AIMessage` for `finalize`.

---

### Graph Node: Tools

Deterministic tool executor. Unchanged by this refactor.

**Lifecycle**: Invoked after each agent turn that contains tool calls. Executes tools in parallel per LangGraph defaults.

**Relationships**: Reads `AIMessage.tool_calls`; emits `ToolMessage` per tool.

---

### Graph Node: Reflect

Deterministic reflection checkpoint. Builds a textual summary of tool results for the agent's next turn. Unchanged by this refactor.

**Lifecycle**: Invoked after each `tools` execution. Pure Python, no LLM.

**Relationships**: Reads `ToolMessage` list; emits reflection summary as synthetic message for the agent.

---

### Graph Node: Finalize

Post-processing node. Derives observability metadata and extracts agent-declared confidence/grounding. Becomes fully deterministic in this refactor — no LLM call.

| Attribute | Type | Description |
|-----------|------|-------------|
| name | string | `finalize` |
| parse_function | callable | `_parse_agent_metadata(message: AIMessage) -> dict` |
| fallback | object | `{confidence: "unknown", grounding: "not_applicable"}` when tag missing |
| observability_counters | list | `agent_metadata_emitted_total`, `agent_metadata_missing_total` |

**Lifecycle**: Invoked once at the end of every query path (both agent and direct_response).

**Relationships**: Reads final `AIMessage`; writes `ExecutionMeta` fields to state; triggers cross-session memory update (Spec 016).

---

### State: RetrievalState

The shared graph state. Post-refactor schema:

| Field | Type | Status | Notes |
|-------|------|--------|-------|
| `query` | string | Kept | User's original query |
| `messages` | `Annotated[list[BaseMessage], add_messages]` | Kept | Conversation history |
| `errors` | `Annotated[list[str], accumulate_errors]` | Kept | Error accumulator |
| `user_context` | `UserContext` | Kept | user_id, department, role, template_id, template_prompt |
| `tools` | `list[dict]` | Kept | AG-UI tools array from request |
| `ag_ui` | `dict` | Kept | AG-UI namespace |
| `documents` | `list[dict]` | Kept | Uploaded documents for multimodal |
| `tool_rounds` | `Annotated[int, increment_tool_rounds]` | Kept | Iteration counter |
| `_tool_latency_ms` | `Annotated[int, accumulate_latency]` | Kept | Latency accumulator |
| `_graph_start_time` | float | Kept | Start timestamp |
| `execution_meta` | `ExecutionMeta` | Kept | Finalize output |
| `distilled_context` | string | Kept | From Spec 015 |
| `user_profile` | dict | Kept | From Spec 016 |
| `gate_classification` | string | **REMOVED** | Phase 3 — gate deleted |
| `orchestrator_action` | string | **REMOVED** | Phase 3 — gate deleted |
| `orchestrator_response` | string | **REMOVED** | Phase 3 — gate deleted |
| `orchestrator_skipped_retrieval` | boolean | **REMOVED** | Phase 3 — gate deleted |
| `plan` | `QueryExecutionPlan` | **REMOVED** | Phase 1 — planner deleted |
| `plan_guidance` | string | **REMOVED** | Phase 1 — planner deleted |
| `needs_revision` | boolean | **REMOVED** | Phase 2 — verify deleted |
| `verify_retry_count` | int | **REMOVED** | Phase 2 — verify deleted |
| `verify_passed_clean` | boolean | **REMOVED** | Phase 2 — verify deleted |
| `skip_grounding_check` | boolean | **REMOVED** | Phase 2 — verify deleted |
| `grounding_assessment` | `GroundingAssessment` | **REMOVED** | Phase 2 — verify deleted |

**Relationships**: State flows through each node; `add_messages` reducer handles message appends; custom reducers preserved.

---

### Prompt Block: `<tool_policy>`

Guides the agent on when and how to use tools, including greeting handling, creative-task handling, and the clarification tool.

| Attribute | Type | Description |
|-----------|------|-------------|
| position | int | 1 (first block) |
| responsibility | string | Tool-use decision, intent classification, creative-task detection, greeting handling |
| absorbed_from | list | gate (intent classification), agent (existing tool policy) |

---

### Prompt Block: `<parallel_tool_calling>`

Guides the agent on when to fan out across tools in parallel vs when to pick one. Preserved verbatim from PR #21794 (Kamil's fix).

| Attribute | Type | Description |
|-----------|------|-------------|
| position | int | 2 |
| responsibility | string | Parallel fanout principle (complementary data) vs mutual exclusion (alternative interfaces) |
| absorbed_from | list | agent (existing block, preserved) |

---

### Prompt Block: `<conversational_grounding>`

Handles short, context-dependent messages. NEW in this refactor; replaces gate's most critical function.

| Attribute | Type | Description |
|-----------|------|-------------|
| position | int | 3 |
| responsibility | string | Short-message disambiguation using last 2-3 turns of conversation history |
| covers | list | Continuation ("yes", "ok", "go ahead"), tell-me-more, polite acknowledgment, pure greeting, greeting+question mix, user correction |

See `contracts/prompt-blocks.md` for exact text.

---

### Prompt Block: `<ambiguity_handling>`

Guides use of `request_clarification` tool when query has no searchable entities. Preserved verbatim from PR #21800 (Tetiana's fix).

| Attribute | Type | Description |
|-----------|------|-------------|
| position | int | 4 |
| responsibility | string | Call `request_clarification` when no entities/context vs speculative search |
| absorbed_from | list | agent (existing block, preserved) |

---

### Prompt Block: `<data_trust_hierarchy>`

Existing block. Preserved.

### Prompt Block: `<retrieval_thinking_frameworks>`

Existing block. Preserved (Second-Order Effects, Inversion, Triangulation frameworks).

### Prompt Block: `<follow_up_questions>`

Existing block. Preserved.

### Prompt Block: `<output_discipline>`

Existing block. Preserved.

### Prompt Block: `<reflection_checkpoints>`

Existing block. Preserved.

### Prompt Block: `<temporal_context>`

Existing block. Preserved — automatic timestamp injection.

---

### Prompt Block: `<final_answer_review>`

NEW in this refactor. Instructs the agent to check each factual claim against tool evidence before emitting the final answer, with the option to call more tools (iterative refinement) or explicitly qualify weak claims.

| Attribute | Type | Description |
|-----------|------|-------------|
| position | int | N-1 (second to last) |
| responsibility | string | Replace verify node's pre-emission claim check |
| mechanism | string | Prompt-only — relies on model instruction-following |

See `contracts/prompt-blocks.md` for exact text.

---

### Prompt Block: `<final_answer_format>`

NEW in this refactor. Instructs the agent to append `<agent_metadata>` XML tag to its final answer. Always the last block.

| Attribute | Type | Description |
|-----------|------|-------------|
| position | int | N (last) |
| responsibility | string | Define metadata tag schema and emission requirements |
| schema_enforcement | string | Prompt-only with schema example; finalize has fallback for missing tag |

See `contracts/metadata-tag.md` for tag schema.

---

### Agent Metadata Tag

XML-like block appended by the agent to its final answer. Parsed by `finalize`. Stripped from user-visible stream.

```xml
<agent_metadata>
<confidence>high|medium|low|unknown</confidence>
<grounding>fully_grounded|partial|not_applicable</grounding>
<reasoning>One-line explanation for confidence/grounding assessment</reasoning>
</agent_metadata>
```

| Field | Type | Values | Required |
|-------|------|--------|----------|
| `<confidence>` | enum | `high`, `medium`, `low`, `unknown` | yes |
| `<grounding>` | enum | `fully_grounded`, `partial`, `not_applicable` | yes |
| `<reasoning>` | string | free text, ≤ 200 chars | yes |

**Validation**:

- Tag must be balanced (`<agent_metadata>...</agent_metadata>`).
- Values must be from enum list; finalize treats invalid values as `unknown`.
- Tag must appear at end of final `AIMessage.content`; if mid-content, filter still strips but emits observability event.

**Emission observability**:

- `agent_metadata_emitted_total` — counter, incremented on successful parse.
- `agent_metadata_missing_total` — counter, incremented when tag absent.
- `agent_metadata_malformed_total` — counter, incremented when tag present but unparseable.

---

### Feature Flags

Config-only rollback switches in `configs/infra.yaml`.

| Flag | Type | Default | Rollback Target |
|------|------|---------|-----------------|
| `graph.planner_enabled` | boolean | `false` | Re-enables Phase 1 (planner node) |
| `graph.verify_node_enabled` | boolean | `false` | Re-enables Phase 2 (verify node) |
| `graph.gate_node_enabled` | boolean | `false` | Re-enables Phase 3 (conversational_gate) |
| `graph.finalize_llm_confidence` | boolean | `false` | Re-enables Phase 4 (finalize LLM call) |

**Lifecycle**: Set at container startup; read by graph compilation. Toggling requires restart (acceptable for operational rollback).

---

### ExecutionMeta (Downstream Contract)

Downstream-visible output object. Preserved schema; derivation changes.

| Field | Type | Source (Post-Refactor) | Notes |
|-------|------|-----------------------|-------|
| `tool_rounds` | int | observable state | unchanged |
| `source_count` | int | observable state (count of `ToolMessage`) | unchanged |
| `errors` | list[str] | observable state | unchanged |
| `tokens_used` | int | LLM response usage | unchanged |
| `latency_ms` | float | wall-clock timing | unchanged |
| `intent_label` | string | agent metadata `<reasoning>` field + heuristics | was gate output |
| `confidence` | enum | agent metadata `<confidence>` field | was finalize LLM output |
| `grounding` | enum | agent metadata `<grounding>` field | was verify node output |
| `trace_id` | string | Phoenix span ID | unchanged |

**Downstream consumers**:

- `glass-box-be` — reads `ExecutionMeta` from SSE metadata events; no code changes needed.
- `glass-box-fe` — displays `confidence` badge; no code changes; same field name.
- `retrieval-agent-ui` — same as above.

---

## Entity Relationships

```text
User Request (HTTP POST /copilot)
    │
    ▼
copilot.py route ──────────────────────────┐
    │                                        │
    ▼                                        │
Graph.ainvoke(state)                         │
    │                                        │
    ├── route_entry (conditional)           │
    │     ├── tools == [] ──► direct_response ──► finalize ──► END
    │     └── tools > 0 ──► agent                              │
    │                          │                               │
    │                          ├── agent emits tool_calls      │
    │                          │     ▼                          │
    │                          │   tools (HTTP to KB etc)      │
    │                          │     ▼                          │
    │                          │   reflect (deterministic)     │
    │                          │     ▼                          │
    │                          └── back to agent (iterative    │
    │                              refinement loop, max_rounds)│
    │                                                          │
    │                          Agent emits final AIMessage     │
    │                          with <agent_metadata> tag       │
    │                                    ▼                      │
    │                          finalize (parse tag)            │
    │                                    ▼                      │
    │                                   END ───────────────────┘
    │
    ▼
SSE stream emission
    │
    └── _strip_agent_metadata(content)
        └── Frontend sees clean content; raw XML never visible
```

## State Transitions

**Post-refactor query lifecycle**:

```text
[Request received] ──► [route_entry decision]
                              │
                              ├── tools empty ──► [direct_response path]
                              │                         │
                              │                         ▼
                              │                   [finalize]
                              │                         │
                              │                         ▼
                              │                       [END]
                              │
                              └── tools present ──► [agent turn 1]
                                                          │
                                                          ▼
                                                    [tool calls?]
                                                       │        │
                                                    yes│        │no (final answer)
                                                       ▼        │
                                                    [tools]     │
                                                       ▼        │
                                                   [reflect]    │
                                                       ▼        │
                                                 [agent turn N] │
                                                       │        │
                                                       └────────┘
                                                            ▼
                                                   [agent emits final +
                                                    <agent_metadata>]
                                                            ▼
                                                       [finalize]
                                                            ▼
                                                          [END]
```

No implicit state machines beyond the ReAct loop. Round count gated by `max_tool_rounds` from `infra.yaml`.
