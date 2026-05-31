# Contract: LRA tool wrapper (internal)

Defines the shape the dynamically-generated Thinky `BaseTool` subclass presents to the rest of the LRA graph. Everything downstream (`tool_node`, `finalize`, `copilot` AG-UI emitter, `PublicState` exposure) relies on this contract.

---

## Tool identity

Each `SkillDescriptor` produces one `BaseTool`:

| LangChain attribute | Source | Example |
|---|---|---|
| `name` | `descriptor.id` | `"powerpoint-deck"` |
| `description` | `descriptor.short_description` (≤ 140 chars) | `"Create a .pptx deck with imagery and speaker notes."` |
| `args_schema` | `pydantic.create_model()` from `descriptor.parameters` JSON Schema | Empty object model for the three live skills |
| `return_direct` | `False` | Standard — result flows through `tool_node` |
| `handle_tool_error` | `True` (configured at ToolNode level) | Safety net; wrapper itself never raises on failure (see below) |

---

## `_arun` contract

```python
async def _arun(**kwargs) -> str:
    """
    Returns a JSON-serialised string (ToolMessage.content shape).
    Never raises; all failure modes are encoded in the envelope.
    """
```

### Inputs

- `**kwargs`: validated instance of the tool's `args_schema` (LangChain handles validation upstream).
- Implicit (via contextvars): correlation id, user id, current LangGraph thread id, current `RetrievalState` snapshot for context composition.

### Output — success envelope

```json
{
  "status": "success",
  "skill": "powerpoint-deck",
  "artifact": {
    "name": "q4-attrition-deck.pptx",
    "url": "/api/thinky-artifacts/thread-abc-123/q4-attrition-deck.pptx",
    "size_bytes": 284160,
    "content_type": "application/vnd.openxmlformats-officedocument.presentationml.presentation"
  },
  "display": {"title": "Q4 Attrition — 6 slides"},
  "latency_ms": 18842,
  "action_run_id": "ar-7f3c-9b2a"
}
```

### Output — failure envelope

```json
{
  "status": "failure",
  "skill": "powerpoint-deck",
  "error": "The skills service is temporarily unavailable.",
  "error_code": "circuit_breaker_open",
  "latency_ms": 512,
  "action_run_id": null
}
```

`error_code` values: see the error-code taxonomy in [data-model.md](../data-model.md#error-code-taxonomy-in-toolmessage-failure-envelope).

---

## URL rewrite rule (MUST)

Before returning the success envelope, the wrapper MUST rewrite `artifact.url`:

```
from:  /artifacts/{conversation_id}/{filename}
to:    {THINKY_ACTIONS__ARTIFACT_PROXY_PREFIX}/{conversation_id}/{filename}
       (default prefix: /api/thinky-artifacts)
```

Rewrite is applied exactly once, using string parsing on the path (NOT URL parsing — the URL is guaranteed to be server-relative).

**Negative case**: If the incoming `artifact.url` does not match `/artifacts/{cid}/{file}`:
- Log a warning (`malformed_artifact_path`).
- Emit `status: "failure"`, `error_code: "malformed_upstream"`.
- Do not forward a URL that could leak internal routing to FE.

---

## Context composition (what the wrapper sends to Thinky)

The wrapper builds an `ExecuteLRARequest` from:

| Request field | Source inside LRA |
|---|---|
| `skill` | `descriptor.id` (this wrapper's own identity) |
| `prompt` | **Case 3**: tool-call arguments carry a `prompt` string if the skill declared one, else the last HumanMessage in `state.messages`. **Case 2**: the trailing text after the slash command, set in `state.skill_dispatch_request.prompt`. |
| `content` | Agent-composed retrieval evidence, if any, pulled from recent `ToolMessage`s. Optional. |
| `params` | Tool-call arguments (minus `prompt`/`content` if the LLM put those there), or `None`. |
| `conversation_id` | LangGraph `config.configurable.thread_id`. |
| `conversation_history` | `convert_to_openai_messages(distilled_view(state.messages))`, capped at 20 msgs / 100 KB. Oldest-first truncation. |
| `retrieval_context` | `{summary, sources}` envelope derived from recent retrieval results, if accessible. Capped at 50 KB serialised. Optional. |
| `budget_ms` | `min(int(descriptor.expected_latency_ms * 1.5), 120_000)` unless the caller supplied an override. |
| `action_run_id` | `None` in v1. Model reserves the field; wire payload excludes it. |

---

## Relationship to `tool_node`

The wrapper returns a JSON string. `tool_node` wraps it in a `ToolMessage` whose `content` is that string and whose `tool_call_id` is the one emitted by the LLM.

Per-tool override in `configs/tools.yaml`:

```yaml
tools:
  powerpoint-deck:
    max_result_chars: 0     # no capping; envelope is small but URL must be preserved intact
    zero_cost: true          # does not count toward max_tool_iterations
  html-presentation:
    max_result_chars: 0
    zero_cost: true
  html-landing-pages:
    max_result_chars: 0
    zero_cost: true
```

The same overrides apply for any Thinky tool by id. The loader MAY inject these defaults automatically for every tool it produces, keeping `tools.yaml` as an override surface rather than a required enumeration.

---

## Relationship to AG-UI / FE

The `ToolMessage` emitted is surfaced to FE via the existing `TOOL_CALL_RESULT` event. FE renders the JSON payload: if `status == "success"`, it shows the artifact link (`artifact.url`, which is now the GBBE-relative path) and optional `display` hints. No AG-UI protocol change.

---

## Relationship to `finalize` and the judge

- Case 3: `finalize` runs normally. The agent's final AIMessage (the "here is your deck" summary) is the judge's input when enabled.
- Case 2: `skill_dispatch` sets `state.was_skill_dispatch = True`. `finalize` reads this flag and skips `extract_preference_signals()` and online-eval dispatch. Judge auto-skips on empty `final_answer` (belt-and-braces; the flag is the explicit signal for observers).

---

## Tool registration

Thinky tools are registered via `ToolRegistry.register_dynamic(tool)` on each catalog refresh. The registry's public listing (`GET /api/glass-box/tools`) merges Thinky tools alongside AKB tools when `THINKY_ACTIONS__ENABLED=true`. When disabled, the listing behaves exactly as today.
