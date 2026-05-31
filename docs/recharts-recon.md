# Recharts Migration — Codebase Recon

Created: 2026-04-29  
Last Updated: 2026-04-29  
Author: Korwin  
Related: Recharts migration ticket (Glassbox), AI-526 (cost tracking foundation)

## TL;DR

- The existing chart template is `mermaid_chart`, a utility tool at `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py` with explicit loader/config registration, Instructor-over-LiteLLM generation, validation/sanitization, retry handling, and fenced Mermaid output.
- Tool availability is not auto-discovered. A new `data_chart` needs explicit config/schema/export/loader registration, plus `usage_guidance_for_llm` for prompt-level routing.
- Internal utility-tool LLM calls should produce Phoenix LiteLLM spans through module-level `litellm.acompletion` instrumentation, but Mermaid-specific Phoenix receipt is not covered by tests and needs runtime verification.
- `_cost_entries` is separate from tracing. When populated, it flows into graph state, FE-visible `ExecutionMeta.cost_breakdown`, Phoenix finalize span attributes, and Postgres `cost_records`.
- Implementation is ready except for external decisions on composed chart secondary-axis semantics and golden execution conventions.

## Recon Methodology

Three sequential Cursor recon passes were performed with Opus 4.7 High Thinking in read-only mode. Each pass required file:line evidence for claims, and implementation design/code drafting was intentionally deferred. Pass 1 covered existing chart tooling, registration, config, observability, and tests; Pass 2 covered runtime integration mechanics; Pass 3 focused on Phoenix tracing and Spec 022 cost flow.

## Implementation Decisions (post-recon)

- Tool category: `utility`, matching `mermaid_chart` and the lane-verifier treatment of utility tools.
- LLM model: default generation model, currently `vertex_ai/gemini-2.5-flash`, through `get_tool_llm_config()`; no per-tool model override exists today.
- JSON keys: snake_case for consistency with existing utility tool schemas and outputs; camelCase has no established backend precedent.
- Cost tracking: full `_cost_entries` integration using Instructor `create_with_completion()` so token usage can be extracted and passed through `collect_tool_cost_entry(build_cost_entry(...))`.
- Composed chart secondary axis: needs FE/ticket-author coordination because no backend or FE contract is present in this repo.
- Goldens execution: needs unification with existing patterns because YAML goldens and scripted golden suites currently follow different paths.

## Tool Structure (Pass 1)

### File location and anatomy

- `mermaid_chart` exists at `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py`; the file is 492 lines long, ending at `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:492`.
- The Pydantic output model is simple: no validators, aliases, `model_config`, or field serializers. Source: `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:161-175`.

```161:175:src/retrieval_agent/tools/definitions/utility/mermaid_chart.py
class MermaidOutput(BaseModel):
    """Structured output from the Mermaid generation LLM call."""

    diagram_type: str = Field(
        description=(
            "The Mermaid diagram type chosen (e.g. 'flowchart', 'sequenceDiagram', 'classDiagram')"
        ),
    )
    mermaid_code: str = Field(
        description="The complete, valid Mermaid diagram syntax",
    )
    title: str = Field(
        default="",
        description="Short title describing the diagram",
    )
```

- The system prompt is in the same file. `MERMAID_V11_SYNTAX_GUIDE` is at `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:28-107`; `CHART_SYSTEM_PROMPT` embeds it at `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:109-143`. Guardrails include “Output ONLY valid Mermaid syntax”, “NEVER use ASCII art”, output must start with a Mermaid declaration, and no markdown fences: `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:114-120`.
- Validator: `_validate_mermaid(code: str) -> list[str]` checks empty/invalid start declaration, unquoted special characters in labels, lowercase `end` as a flowchart identifier, ASCII-art characters, markdown fences, and unsafe subgraph titles: `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:183-262`.
- Sanitiser: `_sanitize_mermaid(code: str) -> str` strips markdown fences, quotes labels in `[]` and `{}` when they contain special characters, and rewrites unsafe subgraph titles to `subgraph safe_id["Title"]`: `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:265-337`.
- Retry loop defaults to two attempts via `_DEFAULT_MAX_ATTEMPTS = 2`, overridden by `tools.utility.mermaid_chart.max_attempts`; first attempt uses configured temperature, retries use `max(0.1, cfg_temp - 0.1)`: `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:345-386`.
- Error feedback uses `CHART_FIX_PROMPT` with `ISSUES FOUND` and `ORIGINAL CODE`: `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:145-158`, populated at `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:425-434`.
- Tool wrapper: `@tool("mermaid_chart")`, signature `async def mermaid_chart_tool(query: str) -> dict[str, Any]`, returning `diagram_type`, `title`, and fenced `mermaid_code` on success, or `error` plus truncated `query` on failure: `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:443-491`.
- Output fencing is literal: `f"```mermaid\n{output.mermaid_code}\n```"` at `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:470-483`.
- LLM client uses Instructor over LiteLLM, not LangChain `ChatLiteLLM`: `instructor.from_litellm(litellm.acompletion, mode=instructor.Mode.JSON)` at `src/retrieval_agent/tools/definitions/utility/_llm_helpers.py:52-55`. It reads `settings.generation.model`, with Vertex kwargs when the model starts `vertex_ai/`: `src/retrieval_agent/tools/definitions/utility/_llm_helpers.py:39-60`.
- Current default model is `vertex_ai/gemini-2.5-flash`: `configs/generation.yaml:24-34`.

### Registration mechanism (6 places)

Registration is explicit, not directory auto-discovery or decorator-only registration.

1. Create the implementation module: `src/retrieval_agent/tools/definitions/utility/data_chart.py`, mirroring the established module shape of `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:443-491`.
2. Export the tool from utility `__init__.py`; `mermaid_chart_tool` is exported there today and `data_chart_tool` is absent: `src/retrieval_agent/tools/definitions/utility/__init__.py:3-18`.
3. Import the tool inside `_load_utility_tools`; current utility import list is explicit: `src/retrieval_agent/tools/registry/loader.py:520-529`.
4. Register metadata in `_load_utility_tools`; Mermaid registration is gated by `enabled` and builds `ToolMetadata(id="mermaid_chart", ...)`: `src/retrieval_agent/tools/registry/loader.py:606-629`.
5. Add a typed config field; `UtilityToolsConfig` currently has no `data_chart` field: `src/retrieval_agent/core/config.py:495-506`.
6. Add a `configs/tools.yaml` entry; Mermaid's entry is the concrete template: `configs/tools.yaml:551-569`.

### Routing

- LLM tool binding happens in the `agent` node. It resolves enabled tool IDs from state, gets `BaseTool`s from the registry, constructs `ChatLiteLLM`, then calls `model.bind_tools(tools)`: `src/retrieval_agent/graph/nodes/agent.py:1958-2019`.
- Tool execution happens through a singleton LangGraph `ToolNode` containing all registered executable tools, wrapped by AG-UI and configured with `handle_tool_errors=True`: `src/retrieval_agent/graph/nodes/tool_node.py:538-557`.
- Routing between `mermaid_chart` and a future `data_chart` is dual-layer: native tool schemas/descriptions bound through `bind_tools(...)`, plus an injected prompt guide. `_build_tool_guide()` inserts `usage_guidance_for_llm` into “## Available Tools”: `src/retrieval_agent/graph/nodes/agent.py:1068-1109`. The guide is appended into the system prompt at `src/retrieval_agent/graph/nodes/agent.py:1597-1646`.
- `prompt_description` is stored in metadata/config, but `_build_tool_guide()` prefers `usage_guidance_for_llm`, then `metadata.description`; it does not use `prompt_description`: `src/retrieval_agent/graph/nodes/agent.py:1096-1107`.

### tools.yaml schema

- `configs/tools.yaml` exists. Mermaid's entry is `configs/tools.yaml:551-569` with `enabled`, `display_name`, `description`, `prompt_description`, `icon`, `temperature`, `max_attempts`, `usage_guidance_for_llm`, and `usage_guidance_for_fe`.
- `usage_guidance_for_llm` is real, not invented. It exists on `SingleToolConfig`: `src/retrieval_agent/core/config.py:454-469`, on `ToolMetadata`: `src/retrieval_agent/tools/registry/models.py:87-90`, is copied for Mermaid in loader: `src/retrieval_agent/tools/registry/loader.py:620-624`, and is injected into the agent prompt: `src/retrieval_agent/graph/nodes/agent.py:1096-1102`.
- `usage_guidance_for_fe` appears in Mermaid's YAML, but `SingleToolConfig` allows unknown fields via `model_config = ConfigDict(extra="allow")`: `src/retrieval_agent/core/config.py:454-458`. The Mermaid loader does not pass `usage_guidance_for_fe` into `ToolMetadata`; contrast `src/retrieval_agent/tools/registry/loader.py:606-627` with request clarification at `src/retrieval_agent/tools/registry/loader.py:679-682`.
- YAML loading is centralized in `Settings`; `_find_yaml_files()` discovers `configs/*.yaml`, sorted so later files overlay earlier files, and `YamlConfigSettingsSource` participates in `settings_customise_sources`: `src/retrieval_agent/core/config.py:873-889`, `src/retrieval_agent/core/config.py:952-972`.
- Feature flagging by `enabled` is real. Loader checks `enabled` for domains, capabilities, web tools, Mermaid, and other utility tools: `src/retrieval_agent/tools/registry/loader.py:157-160`, `src/retrieval_agent/tools/registry/loader.py:223-227`, `src/retrieval_agent/tools/registry/loader.py:363-365`, `src/retrieval_agent/tools/registry/loader.py:606-629`.

## Integration Mechanics (Pass 2)

### LLM helper contract

- `get_tool_llm_config()` takes no arguments and returns `ToolLLMConfig(model, vertex_kwargs, instructor_client)`: `src/retrieval_agent/tools/definitions/utility/_llm_helpers.py:21-30`.
- It always reads `get_settings().generation`, specifically `settings.model`, plus Google project/location only when `settings.model.startswith("vertex_ai/")`: `src/retrieval_agent/tools/definitions/utility/_llm_helpers.py:39-60`.
- It does not read per-tool `temperature`, `max_tokens`, or `max_attempts`; Mermaid reads temperature/attempts separately from `get_tools_config().utility.mermaid_chart`: `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:369-397`.
- A different model cannot be specified through this helper today except by changing global `generation.model`; `SingleToolConfig` allows extra fields, but `_llm_helpers.py` ignores them: `src/retrieval_agent/core/config.py:454-469`.

### Cost tracking API

- `collect_tool_cost_entry(entry: dict[str, Any]) -> None` appends a prebuilt dict to a context-var list only if collection is active: `src/retrieval_agent/graph/cost_tracking.py:18-43`.
- Cost entry shape is built by `build_cost_entry(...)`; required keyword-only args are `provider`, `model`, and `node_name`, while tokens/cost/tool/origin have defaults: `src/retrieval_agent/graph/cost_tracking.py:169-213`.
- Perplexity computes cost before collecting: direct API cost if present, otherwise `compute_llm_cost(...)`, then `collect_tool_cost_entry(build_cost_entry(...))`: `src/retrieval_agent/tools/definitions/web_search/_perplexity_factory.py:94-132`.
- AKB usage is parsed from `usage.entries`; each entry is converted by `capture_akb_usage(...)`: `src/retrieval_agent/graph/cost_tracking.py:216-337`, with the collection call at `src/retrieval_agent/graph/cost_tracking.py:283-296`.
- Tool-node collection wraps the whole ToolNode invocation, so tools do not need to check active state; inactive collection is a no-op: `src/retrieval_agent/graph/nodes/tool_node.py:1078-1086`.
- For LRA `ChatLiteLLM` calls, token counts come from `AIMessage.usage_metadata`: `src/retrieval_agent/graph/nodes/agent.py:2158-2177`. For current Instructor-over-LiteLLM utility calls, Mermaid receives only `MermaidOutput`; no usage extraction is present.

### Disabled tool behavior

- Disabled config prevents registration. Loader gates Mermaid on `getattr(mermaid_cfg, "enabled", False)`: `src/retrieval_agent/tools/registry/loader.py:606-629`. Other utility/web/domain loaders follow the same pattern: `src/retrieval_agent/tools/registry/loader.py:157-160`, `src/retrieval_agent/tools/registry/loader.py:363-365`, `src/retrieval_agent/tools/registry/loader.py:537-661`.
- `_build_tool_guide()` receives only the resolved tool list, so disabled/unregistered tools are absent from the guide: `src/retrieval_agent/graph/nodes/agent.py:1068-1109`.
- `bind_tools()` receives only tools obtained from `registry.get_tool(tid)`; unknown/unregistered IDs are skipped: `src/retrieval_agent/graph/nodes/agent.py:1958-2019`.
- Per-request enablement exists via AG-UI `state["tools"]`; docs call this “strict mode” and say the agent uses only explicitly enabled tools: `docs/best-practices/copilotkit.md:65-87`.
- Invalid request tool IDs are ignored in practice by lookup, and an integration test asserts response still succeeds with `nonexistent_tool`: `tests/integration/test_live_agui.py:481-490`.

### Tool execution path

- Runtime flow: agent LLM emits `AIMessage.tool_calls`; graph routes to `tools`; `tool_node_fn` delegates to LangGraph `ToolNode`; returned `ToolMessage`s are appended to state.
- The route decision is explicit: `should_continue(...)` routes to `"tools"` when `last_msg.tool_calls` exists, otherwise `"finalize"`: `src/retrieval_agent/graph/retrieval_graph.py:280-327`.
- ToolNode is built from registered `BaseTool` references; LangGraph owns name lookup internally: `src/retrieval_agent/graph/nodes/tool_node.py:538-557`.
- Utility/domain/web tools pass through the same AG-UI wrapper. The wrapper uses `request.tool_call["name"]`, calls `execute(request)`, then emits a result preview from `ToolMessage.content`: `src/retrieval_agent/graph/subgraphs/agui_wrapper.py:33-140`.
- Tool result capping treats messages generically by `ToolMessage.name`; structured tools like `mermaid_chart` default to no truncation: `src/retrieval_agent/graph/nodes/tool_node.py:36-51`, `src/retrieval_agent/graph/nodes/tool_node.py:103-176`.
- After execution, `result["messages"]` is set to the ToolMessages plus optional system hints/advisories: `src/retrieval_agent/graph/nodes/tool_node.py:1137-1170`.
- Exact dict-to-`ToolMessage.content` serialization happens inside LangGraph `ToolNode`, not in this repo.

### CamelCase serialization

- No `Field(alias=...)`, `serialization_alias`, `validation_alias`, or `model_dump_json(by_alias=True)` pattern was found in `src/retrieval_agent`.
- Existing utility tool schemas use snake_case fields directly, e.g. `allow_free_text`: `src/retrieval_agent/tools/definitions/utility/request_clarification.py:34-47`, and output JSON also uses snake_case: `src/retrieval_agent/tools/definitions/utility/request_clarification.py:82-89`.
- Date/time and currency utility outputs return snake_case dict keys such as `day_of_week`, `utc_offset`, `from_currency`, and `to_currency`: `src/retrieval_agent/tools/definitions/utility/date_time.py:56-63`, `src/retrieval_agent/tools/definitions/utility/currency_converter.py:73-82`.
- Existing `ConfigDict` usage is `extra="allow"` / `extra="ignore"` / settings config, not alias behavior: `src/retrieval_agent/core/config.py:454-469`, `src/retrieval_agent/core/thinky_actions_models.py:14-18`.
- No central snake_case-to-camelCase serializer exists in the backend. Instructor uses the Pydantic `response_model` in JSON mode: `src/retrieval_agent/tools/definitions/utility/_llm_helpers.py:52-55`.

### Routing strength

- Static prompt is large: `AGENT_SYSTEM_PROMPT` starts at `src/retrieval_agent/graph/nodes/agent.py:96`, and dynamic `{app_context}{tool_guide}` is appended at `src/retrieval_agent/graph/nodes/agent.py:549`.
- Runtime logs record `system_prompt_length`, `tool_count`, and tool names, but this is logging, not a correctness guarantee: `src/retrieval_agent/graph/nodes/agent.py:2101-2117`.
- Default config appears to register/bind about 12 tools when all visible tools are sent. Evidence spans enabled config at `configs/tools.yaml:153-305`, `configs/tools.yaml:493-604`, plus auto-injection of internal domain/default tools at `src/retrieval_agent/graph/nodes/agent.py:607-637`.
- Existing routing tests cover paradigms and lane verifier behavior, not “pick `mermaid_chart` vs another chart tool.” Utility tools are excluded from lane paradigms: `tests/unit/test_tool_node_verifier.py:58-66`.
- Integration tests explicitly acknowledge LLM tool selection is non-deterministic: `tests/integration/test_live_agui.py:240-255`.
- Once normal tools are bound, within-tool choice is LLM-driven. Deterministic `slash_dispatch` exists only for Thinky Actions slash intent and still routes to `agent`: `src/retrieval_agent/graph/nodes/slash_dispatch.py:1-21`.

### Shared state

- Shared request state exists via context vars for user ID, personal RAG document IDs, and current turn messages: `src/retrieval_agent/context/request_context.py:1-63`. `tool_node_fn` sets all three before ToolNode execution: `src/retrieval_agent/graph/nodes/tool_node.py:920-962`.
- Tool batch starts/stops shared cost collection around execution: `src/retrieval_agent/graph/nodes/tool_node.py:1078-1086`.
- Graph state accumulates generic `messages`, `tool_output_metas`, `_cost_entries`, tool latency, and execution meta; no chart-specific state keys were found: `src/retrieval_agent/graph/state.py:232-258`.
- Tool output metadata groups results by `ToolMessage.name`; two chart tools do not collide if their tool names differ: `src/retrieval_agent/graph/nodes/tool_node.py:823-900`.
- No chart-specific pre/post hook such as `diagram_emitted` was found. Existing hooks/events are generic AG-UI lifecycle events and Perplexity-specific progress events: `src/retrieval_agent/graph/subgraphs/agui_wrapper.py:52-127`, `docs/contracts/tool-call-progress.md:10-29`.

## Observability and Cost Flow (Pass 3)

### Phoenix auto-tracing

- `openinference-instrumentation-litellm` is a dependency floor, not an exact pin: `pyproject.toml:32-35`.
- `mermaid_chart` uses a per-call Instructor client over module-level `litellm.acompletion`: `src/retrieval_agent/tools/definitions/utility/_llm_helpers.py:52-55`, called via `config.instructor_client.chat.completions.create(...)` at `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:395-397`.
- Repo tracing setup says LiteLLM instrumentation captures “all LiteLLM calls”: `src/retrieval_agent/observability/client.py:340-346`.
- OpenInference LiteLLM source/docs confirm module-level monkey patching: `LiteLLMInstrumentor` imports `litellm`, stores original functions, and `setattr(litellm, "acompletion", wrapper)`. The `acompletion` wrapper starts a span named `acompletion`, calls the original function, finalizes the span, and token-count attributes are set from `result.usage` if present.
- A live AG-UI integration test can exercise `mermaid_chart`, but only asserts events/text, not Phoenix spans: `tests/integration/test_live_agui.py:424-431`, `tests/integration/test_live_agui.py:444-449`.
- No utility-tool-path tracing disable was found in `src/retrieval_agent/tools/definitions/utility`.
- Concrete Pass 3 conclusion: in production with Phoenix configured and LiteLLM instrumentation initialized before the tool runs, Mermaid's internal Gemini Flash calls should produce `acompletion` spans with token counts when LiteLLM returns `usage`; however, actual Mermaid-specific Phoenix receipt remains runtime-verification only.

### _cost_entries flow (Spec 022)

- Tool execution starts/stops collection around `ToolNode`; empty collections are not attached to graph state: `src/retrieval_agent/graph/nodes/tool_node.py:1078-1086`, `src/retrieval_agent/graph/nodes/tool_node.py:1138-1143`.
- `finalize.py` filters `_cost_entries` to current-turn entries, computes `lra_cost_usd` and `total_cost_usd`, and builds `cost_breakdown`: `src/retrieval_agent/graph/nodes/finalize.py:1031-1070`, `src/retrieval_agent/graph/nodes/finalize.py:1071-1085`.
- Cost line items are added to FE-visible `ExecutionMeta`: `src/retrieval_agent/graph/nodes/finalize.py:1087-1117`. `ExecutionMeta` includes `cost_breakdown`: `src/retrieval_agent/graph/state.py:70-128`, and `PublicState` exposes `execution_meta`: `src/retrieval_agent/graph/state.py:178-200`.
- Aggregate cost data is forwarded to Phoenix as finalize span attributes through `add_node_attributes("finalize", ...)`: `src/retrieval_agent/graph/nodes/finalize.py:1296-1299`, with `execution.total_cost_usd`, `execution.cost_breakdown`, `execution.cost_entry_count`, and `execution.cost_tier` at `src/retrieval_agent/graph/nodes/finalize.py:1356-1364`.
- Non-empty entries are persisted to Postgres via fire-and-forget `insert_cost_records(...)`: `src/retrieval_agent/graph/nodes/finalize.py:1390-1415`.
- Persistence SQL inserts into `cost_records` columns `span_id`, `user_id`, `thread_id`, `provider`, `model`, `node_name`, `tool_name`, `operation`, `origin`, `input_tokens`, `output_tokens`, `cost_usd`, and `cost_source`: `src/retrieval_agent/api/cost_persistence.py:153-158`.
- `finalize_complete` logs aggregate execution metadata, but not raw cost entries: `src/retrieval_agent/graph/nodes/finalize.py:1368-1388`. Persistence logs insert success/failure at debug/warning level: `src/retrieval_agent/api/cost_persistence.py:161-173`.

Destination summary: if a tool calls `collect_tool_cost_entry(...)`, the entry is added to graph state as `_cost_entries`, summarized in FE-visible `execution_meta.cost_breakdown`, emitted to Phoenix as finalize cost attributes, and inserted into Postgres `cost_records` when non-empty.

### Token usage extraction from Instructor

- Instructor v1 support is already used in this repo. `generate_structured_with_usage()` calls `create_with_completion()` and extracts token usage from the raw LiteLLM completion: `src/retrieval_agent/generation/llm.py:687-705`, `src/retrieval_agent/generation/llm.py:737-760`.
- Current Mermaid uses plain `create(...)`, so it gets only the parsed model: `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:372-397`.
- A repo fallback precedent exists for text-based cost estimation with `litellm.completion_cost(...)`, but it estimates cost from prompt/completion text rather than provider token usage: `src/retrieval_agent/evaluation/model_comparison.py:418-427`.
- Minimal source-backed change for usage capture: switch utility-tool Instructor calls from `chat.completions.create(...)` to `chat.completions.create_with_completion(...)`, then read `completion.usage.prompt_tokens`, `completion.usage.completion_tokens`, and `completion.usage.total_tokens`, matching `src/retrieval_agent/generation/llm.py:737-760`.

## Gaps and Plan Mismatches

- `RECHARTS_MIGRATION_PLAN_AGENT_1.md` was not found in the repo; searches for `RECHARTS`, `data_chart`, and `recharts` returned no matches, so direct verification against the plan file is unavailable.
- Adding only a new utility module/export will not make a new tool available. Loader imports/registers tools explicitly, and `UtilityToolsConfig` has no `data_chart` field today: `src/retrieval_agent/tools/registry/loader.py:520-529`, `src/retrieval_agent/core/config.py:495-506`.
- `usage_guidance_for_llm` is real and injected into the agent prompt, but `prompt_description` is not the routing text used when `usage_guidance_for_llm` exists: `src/retrieval_agent/graph/nodes/agent.py:1096-1107`.
- Internal utility LLM calls are expected to be Phoenix/LiteLLM traced, but they are not automatically included in `_cost_entries`; current `mermaid_chart` does not call `collect_tool_cost_entry(...)`: `src/retrieval_agent/graph/cost_tracking.py:39-43`, `src/retrieval_agent/graph/nodes/tool_node.py:1078-1086`.
- Existing chart test coverage is not a dedicated Mermaid unit-test/golden pattern. Mermaid appears in verifier fixture data and live AG-UI invocation only: `tests/unit/test_tool_node_verifier.py:41-49`, `tests/integration/test_live_agui.py:421-432`.
- `usage_guidance_for_fe` appears in YAML but is not passed into Mermaid `ToolMetadata`: `configs/tools.yaml:551-569`, `src/retrieval_agent/tools/registry/loader.py:606-627`.
- No camelCase alias/serializer precedent was found; existing utility tool schemas and outputs use snake_case: `src/retrieval_agent/tools/definitions/utility/request_clarification.py:34-47`, `src/retrieval_agent/tools/definitions/utility/date_time.py:56-63`, `src/retrieval_agent/tools/definitions/utility/currency_converter.py:73-82`.
- Exact frontend `data_chart`/Recharts contract, including composed chart secondary-axis semantics, is absent from this backend repo. Searches found no `data_chart`, `DataChart`, `Recharts`, `ComposedChart`, `xKey`, `valueFormat`, `yDomain`, or `secondaryYKey` contract.
- Golden execution is split: YAML datasets exist and are statically checked, while `make golden-suite` runs an inline scripted suite rather than loading `tests/golden/datasets`: `tests/golden/datasets/gate_golden.yaml:1-22`, `tests/unit/test_gray_area_goldens.py:1-6`, `tests/unit/test_gray_area_goldens.py:26-60`, `Makefile:528-546`, `scripts/golden_query_suite.py:1-19`, `scripts/golden_query_suite.py:265-379`.
- Mermaid-specific Phoenix span receipt is not covered by tests/fixtures; runtime verification is still needed: `tests/integration/test_live_agui.py:424-431`, `tests/integration/test_live_agui.py:444-449`.

## Implementation Plan (post-recon)

### Files to create

- `src/retrieval_agent/tools/definitions/utility/data_chart.py`
- `tests/unit/test_data_chart.py`
- `tests/golden/datasets/data_chart_goldens.yaml` or equivalent path, pending goldens unification

### Files to modify (registration — 6 places)

1. `src/retrieval_agent/tools/definitions/utility/data_chart.py` — new utility tool implementation following the Mermaid module anatomy from `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:443-491`.
2. `src/retrieval_agent/tools/definitions/utility/__init__.py` — export `data_chart_tool`; Mermaid export precedent is `src/retrieval_agent/tools/definitions/utility/__init__.py:3-18`.
3. `src/retrieval_agent/tools/registry/loader.py` — add explicit utility import near `src/retrieval_agent/tools/registry/loader.py:520-529`.
4. `src/retrieval_agent/tools/registry/loader.py` — add explicit enabled-gated metadata registration near Mermaid's block at `src/retrieval_agent/tools/registry/loader.py:606-629`.
5. `src/retrieval_agent/core/config.py` — add `data_chart` to `UtilityToolsConfig`; current fields are at `src/retrieval_agent/core/config.py:495-506`.
6. `configs/tools.yaml` — add `data_chart` alongside the Mermaid config template at `configs/tools.yaml:551-569`.

### Files to modify (cost tracking retrofit)

- `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py` — switch from `create(...)` to `create_with_completion(...)`, extract provider usage, compute/build/collect a cost entry. Current call site: `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:372-397`; usage extraction precedent: `src/retrieval_agent/generation/llm.py:737-760`; cost collection precedent: `src/retrieval_agent/tools/definitions/web_search/_perplexity_factory.py:94-132`.
- `src/retrieval_agent/tools/definitions/utility/data_chart.py` — use the same pattern from day one.

### Open coordination items

- Composed chart secondary axis representation: FE/ticket author decision required.
- Goldens execution path unification: ticket author/team decision required.
- Cost tracking scope confirmation: proposal from post-recon context is to include both `data_chart` and `mermaid_chart` in `_cost_entries`.

## Estimated Effort

The source recons established the implementation surfaces and the requested planning estimate is 3-5 days. A detailed effort breakdown was not present in the recon outputs themselves, so this section preserves only the source-backed work areas:

- Tool implementation and registration: create `data_chart.py`, export it, add loader/config/YAML registration.
- Cost tracking retrofit: update `mermaid_chart` and implement `data_chart` with `create_with_completion()` plus `_cost_entries` collection.
- Tests and goldens: add focused unit coverage and align golden placement/execution with the team decision.
- Coordination buffer: resolve secondary-axis semantics and golden execution path before finalizing spec details.

## Verification References

### Mermaid tool structure

- `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:28-107` — Mermaid syntax guide.
- `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:109-143` — chart system prompt.
- `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:114-120` — key prompt guardrails.
- `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:145-158` — chart fix prompt.
- `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:161-175` — `MermaidOutput`.
- `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:183-262` — validator.
- `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:265-337` — sanitizer.
- `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:345-386` — generation loop and retry settings.
- `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:372-397` — current Instructor call.
- `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:425-434` — error feedback population.
- `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:443-491` — `@tool` wrapper.
- `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:470-483` — output fencing.
- `src/retrieval_agent/tools/definitions/utility/mermaid_chart.py:492` — file length endpoint.

### LLM helper and model config

- `src/retrieval_agent/tools/definitions/utility/_llm_helpers.py:21-30` — `ToolLLMConfig` and helper signature.
- `src/retrieval_agent/tools/definitions/utility/_llm_helpers.py:39-60` — model and Vertex kwargs resolution.
- `src/retrieval_agent/tools/definitions/utility/_llm_helpers.py:52-55` — `instructor.from_litellm(litellm.acompletion, mode=instructor.Mode.JSON)`.
- `configs/generation.yaml:24-34` — default `vertex_ai/gemini-2.5-flash`.
- `src/retrieval_agent/generation/llm.py:687-705` — structured generation with usage contract.
- `src/retrieval_agent/generation/llm.py:737-760` — `create_with_completion()` usage extraction.

### Registration and routing

- `src/retrieval_agent/tools/registry/loader.py:107-129` — loader calls category loaders explicitly.
- `src/retrieval_agent/tools/registry/loader.py:157-160` — domain enabled gating.
- `src/retrieval_agent/tools/registry/loader.py:223-227` — capability enabled gating.
- `src/retrieval_agent/tools/registry/loader.py:363-365` — web enabled gating.
- `src/retrieval_agent/tools/registry/loader.py:520-529` — explicit utility imports.
- `src/retrieval_agent/tools/registry/loader.py:537-661` — utility enabled gating region.
- `src/retrieval_agent/tools/registry/loader.py:606-629` — Mermaid registration block.
- `src/retrieval_agent/tools/registry/loader.py:620-624` — `usage_guidance_for_llm` copied into metadata.
- `src/retrieval_agent/tools/registry/loader.py:679-682` — request clarification `usage_guidance_for_fe` contrast.
- `src/retrieval_agent/tools/definitions/utility/__init__.py:3-18` — utility exports.
- `src/retrieval_agent/tools/registry/models.py:87-90` — `ToolMetadata.usage_guidance_for_llm`.
- `src/retrieval_agent/graph/nodes/agent.py:607-637` — default/internal tool injection.
- `src/retrieval_agent/graph/nodes/agent.py:1068-1109` — `_build_tool_guide()`.
- `src/retrieval_agent/graph/nodes/agent.py:1096-1107` — guide text selection.
- `src/retrieval_agent/graph/nodes/agent.py:1597-1646` — guide appended to system prompt.
- `src/retrieval_agent/graph/nodes/agent.py:1958-2019` — tool resolution and `bind_tools(...)`.
- `src/retrieval_agent/graph/nodes/agent.py:2101-2117` — prompt/tool logging.
- `src/retrieval_agent/graph/retrieval_graph.py:280-327` — route to tools/finalize.
- `src/retrieval_agent/graph/nodes/tool_node.py:538-557` — singleton ToolNode.
- `src/retrieval_agent/graph/subgraphs/agui_wrapper.py:33-140` — AG-UI execution wrapper.

### Config and tools.yaml

- `configs/tools.yaml:153-305` — enabled domain/web tool config evidence.
- `configs/tools.yaml:493-604` — utility tool config evidence.
- `configs/tools.yaml:551-569` — Mermaid entry.
- `src/retrieval_agent/core/config.py:454-469` — `SingleToolConfig`.
- `src/retrieval_agent/core/config.py:495-506` — `UtilityToolsConfig`.
- `src/retrieval_agent/core/config.py:873-889` — YAML file discovery.
- `src/retrieval_agent/core/config.py:952-972` — YAML settings source.

### Cost tracking

- `src/retrieval_agent/graph/cost_tracking.py:18-43` — cost collection contextvar and append API.
- `src/retrieval_agent/graph/cost_tracking.py:39-43` — inactive collection no-op.
- `src/retrieval_agent/graph/cost_tracking.py:169-213` — `build_cost_entry(...)`.
- `src/retrieval_agent/graph/cost_tracking.py:216-337` — AKB usage capture.
- `src/retrieval_agent/graph/cost_tracking.py:283-296` — AKB `collect_tool_cost_entry(build_cost_entry(...))`.
- `src/retrieval_agent/tools/definitions/web_search/_perplexity_factory.py:94-132` — Perplexity cost collection precedent.
- `src/retrieval_agent/graph/nodes/tool_node.py:1078-1086` — start/stop collection.
- `src/retrieval_agent/graph/nodes/tool_node.py:1138-1143` — attach `_cost_entries` when non-empty.
- `src/retrieval_agent/graph/nodes/finalize.py:1031-1070` — filter entries and compute totals.
- `src/retrieval_agent/graph/nodes/finalize.py:1071-1085` — build `cost_breakdown`.
- `src/retrieval_agent/graph/nodes/finalize.py:1087-1117` — `ExecutionMeta` includes cost.
- `src/retrieval_agent/graph/nodes/finalize.py:1296-1299` — `add_node_attributes("finalize", ...)`.
- `src/retrieval_agent/graph/nodes/finalize.py:1356-1364` — Phoenix cost attributes.
- `src/retrieval_agent/graph/nodes/finalize.py:1368-1388` — finalize structured log.
- `src/retrieval_agent/graph/nodes/finalize.py:1390-1415` — fire-and-forget persistence.
- `src/retrieval_agent/api/cost_persistence.py:153-158` — `cost_records` INSERT columns.
- `src/retrieval_agent/api/cost_persistence.py:161-173` — persistence success/failure logs.
- `src/retrieval_agent/graph/nodes/agent.py:2158-2177` — agent cost entry from `AIMessage.usage_metadata`.
- `src/retrieval_agent/evaluation/model_comparison.py:418-427` — `litellm.completion_cost(...)` fallback precedent.

### Observability

- `src/retrieval_agent/server.py:282-291` — tracing startup registration.
- `src/retrieval_agent/server.py:292-298` — Phoenix endpoint/project logging.
- `src/retrieval_agent/observability/client.py:289-323` — `TracerProvider`, resource, OTLP exporter, span processor.
- `src/retrieval_agent/observability/client.py:332-346` — LangChain and LiteLLM instrumentation.
- `src/retrieval_agent/observability/client.py:340-346` — LiteLLM instrumentation captures all LiteLLM calls.
- `src/retrieval_agent/core/config.py:429-434` — default Phoenix endpoint/project.
- `src/retrieval_agent/graph/nodes/tool_node.py:933-936` — capture current span.
- `src/retrieval_agent/graph/nodes/tool_node.py:1026-1038` — attach tool-node span attributes.
- `tests/integration/test_live_agui.py:424-431` — Mermaid live AG-UI query.
- `tests/integration/test_live_agui.py:444-449` — live AG-UI assertions do not check spans.

### Serialization and frontend contract

- `src/retrieval_agent/tools/definitions/utility/request_clarification.py:34-47` — snake_case schema precedent.
- `src/retrieval_agent/tools/definitions/utility/request_clarification.py:82-89` — snake_case output precedent.
- `src/retrieval_agent/tools/definitions/utility/date_time.py:56-63` — snake_case output keys.
- `src/retrieval_agent/tools/definitions/utility/currency_converter.py:73-82` — snake_case output keys.
- `src/retrieval_agent/core/thinky_actions_models.py:14-18` — `ConfigDict` usage not alias-related.
- `docs/observability/dashboard-contract.md:162-187` — generic dashboard chart references, not Recharts tool contract.
- `docs/best-practices/copilotkit.md:37-87` — generic tool enablement contract.
- `docs/contracts/tool-call-progress.md:48-81` — generic tool-call progress contract.

### Tests and dev workflow

- `pyproject.toml:76-85` — dev dependencies.
- `pyproject.toml:111-129` — lint/type config.
- `pyproject.toml:150-158` — pytest config.
- `pyproject.toml:168-179` — additional type/tool config.
- `tests/unit/test_tool_node_verifier.py:41-49` — Mermaid as utility fixture.
- `tests/unit/test_tool_node_verifier.py:58-66` — utility tools excluded from lane paradigms.
- `tests/integration/test_live_agui.py:240-255` — nondeterministic tool-selection note.
- `tests/integration/test_live_agui.py:421-432` — Mermaid live query.
- `tests/integration/test_live_agui.py:481-490` — nonexistent tool tolerated.
- `tests/unit/test_tool_loader.py:6-17` — loader tests use mocks/imports.
- `tests/unit/test_tool_loader.py:37-64` — loader test patch pattern.
- `tests/golden/datasets/gate_golden.yaml:1-22` — YAML golden format.
- `src/retrieval_agent/evaluation/data_model.py:226-244` — JSONL golden model.
- `tests/unit/test_golden_dataset_loader.py:53-64` — JSONL parsing test.
- `tests/unit/test_gray_area_goldens.py:1-6` — static YAML golden checks.
- `tests/unit/test_gray_area_goldens.py:26-60` — YAML validation checks.
- `Makefile:528-546` — `golden-suite` target.
- `scripts/golden_query_suite.py:1-19` — scripted golden suite intro.
- `scripts/golden_query_suite.py:265-379` — inline scripted cases.
- `Makefile:623-637` — `make lint` runs Ruff and mypy.
- `.pre-commit-config.yaml:1-45` — pre-commit hooks.
- `CLAUDE.md:7-23` — project guide overview.
- `CLAUDE.md:67-85` — architecture/graph notes.
- `CLAUDE.md:116-136` — dev commands.

### Shared state and generic tool lifecycle

- `src/retrieval_agent/context/request_context.py:1-63` — request context vars.
- `src/retrieval_agent/graph/nodes/tool_node.py:920-962` — context vars set before tool execution.
- `src/retrieval_agent/graph/state.py:232-258` — generic graph state keys.
- `src/retrieval_agent/graph/nodes/tool_node.py:823-900` — tool output metadata by `ToolMessage.name`.
- `src/retrieval_agent/graph/subgraphs/agui_wrapper.py:52-127` — generic AG-UI lifecycle events.
- `docs/contracts/tool-call-progress.md:10-29` — generic progress event contract.
