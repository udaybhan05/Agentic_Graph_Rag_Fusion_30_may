# Metadata Tag Contract: `<agent_metadata>`

**Branch**: `017-lean-agent-architecture` | **Date**: 2026-03-18

This document is the authoritative schema for the `<agent_metadata>` XML-like tag the agent appends to its final answer. The tag is parsed deterministically by `finalize` and stripped from all user-visible streaming output.

## Purpose

Replace the `finalize` LLM call (which computed confidence/grounding from the answer and sources) with agent self-declaration. The agent already has everything needed to make this assessment — tool results, its own claims, and its own reasoning — so asking a separate LLM to second-guess it is redundant.

## Schema

```xml
<agent_metadata>
<confidence>high|medium|low|unknown</confidence>
<grounding>fully_grounded|partial|not_applicable</grounding>
<reasoning>Free-text explanation, max 200 characters</reasoning>
</agent_metadata>
```

### Field definitions

| Field | Type | Values | Required | Default on parse failure |
|-------|------|--------|----------|--------------------------|
| `confidence` | enum | `high`, `medium`, `low`, `unknown` | yes | `unknown` |
| `grounding` | enum | `fully_grounded`, `partial`, `not_applicable` | yes | `not_applicable` |
| `reasoning` | string ≤ 200 chars | free text, single line | yes | `""` |

### Enum semantics

**`confidence`**:

- `high` — The agent is certain the answer is correct. All factual claims are directly supported by tool results.
- `medium` — The agent is reasonably certain. Most claims are supported; a few are inferred from partial data and explicitly qualified in the answer text.
- `low` — The agent is unsure. Tool results were thin, the agent is speculating in parts, or the data is conflicting. The answer text MUST reflect this with hedging language.
- `unknown` — Default on missing/malformed tag. Finalize uses this as a fallback; the agent should never emit this explicitly.

**`grounding`**:

- `fully_grounded` — Every factual claim is traceable to a specific tool result.
- `partial` — Some claims are tool-grounded; others come from the agent's general reasoning or unsupported inference. The answer text MUST call out the unsupported claims.
- `not_applicable` — No tools were used (greeting, creative task, pure conversational). The question of "grounding" doesn't apply.

## Parsing Contract

### Regex

```python
_AGENT_METADATA_PATTERN = re.compile(
    r"<agent_metadata>\s*"
    r"<confidence>(?P<confidence>[^<]+)</confidence>\s*"
    r"<grounding>(?P<grounding>[^<]+)</grounding>\s*"
    r"<reasoning>(?P<reasoning>[^<]*)</reasoning>\s*"
    r"</agent_metadata>",
    re.DOTALL | re.IGNORECASE,
)
```

### Parser function signature

```python
def _parse_agent_metadata(message: AIMessage) -> dict[str, str]:
    """Extract confidence, grounding, reasoning from an AIMessage.

    Returns defaults (confidence='unknown', grounding='not_applicable',
    reasoning='') when tag is absent or malformed. Emits observability
    counters for emission/missing/malformed cases.
    """
```

### Parse outcomes

| Condition | Counter incremented | Returned values |
|-----------|---------------------|-----------------|
| Tag present, valid enums | `agent_metadata_emitted_total` | Parsed values |
| Tag present, invalid enum value | `agent_metadata_malformed_total` | Defaults (preserve reasoning) |
| Tag absent | `agent_metadata_missing_total` | Defaults |
| Tag malformed (unbalanced, nested, etc.) | `agent_metadata_malformed_total` | Defaults |
| Multiple tags in message | `agent_metadata_malformed_total` | Use last tag only |

### Enum validation

On invalid enum, the fallback is:

- `confidence` invalid → `unknown`
- `grounding` invalid → `not_applicable`
- `reasoning` always taken as-is (even if >200 chars — truncate to 200 with "…")

## Streaming Filter Contract

### Function signature

```python
_AGENT_METADATA_PATTERN = re.compile(
    r"<agent_metadata>.*?</agent_metadata>",
    re.DOTALL | re.IGNORECASE,
)

def _strip_agent_metadata(content: str) -> str:
    """Remove any <agent_metadata>...</agent_metadata> block from content
    before forwarding to the frontend via SSE.
    """
    return _AGENT_METADATA_PATTERN.sub("", content).rstrip()
```

### Applied to

- `TEXT_MESSAGE_CONTENT` SSE events in `src/retrieval_agent/api/routes/copilot.py`
- `StateSnapshotEvent` message content in same file
- Any future event type that carries raw AIMessage content

### Partial-tag handling

Streaming output may arrive token-by-token. A naive filter would emit the opening tag before the closing tag arrives, leaking the XML. Mitigation:

1. Maintain a 500-char sliding buffer of the tail of the currently-streaming message.
2. If the buffer contains `<agent_metadata>` but not yet `</agent_metadata>`, withhold emission of the tail until either (a) the closing tag arrives and the filter strips the whole block, or (b) 2s pass without a closing tag — at which point emit the literal buffered content and increment `agent_metadata_malformed_total`.
3. The 500-char buffer is sufficient because the metadata tag is capped at ~350 chars (three enum fields + 200-char reasoning + surrounding tags).

## Emission Expectations

- **Target emission rate**: ≥95% of agent final answers in production (measured via counter).
- **Below 95%**: Indicates the `<final_answer_format>` block needs strengthening. Tune wording and redeploy.
- **Above 99.5%**: Healthy. No action.

## Observability

Three Prometheus counters added to `src/retrieval_agent/observability/metadata.py`:

| Counter | Description | Alert threshold |
|---------|-------------|-----------------|
| `agent_metadata_emitted_total` | Successful parses | — |
| `agent_metadata_missing_total` | Tag absent | > 5% of total finalize calls |
| `agent_metadata_malformed_total` | Tag present but unparseable | > 0.5% of total finalize calls |

Corresponding Phoenix span attribute `agent.metadata_status` with values `emitted|missing|malformed` added in `finalize_node` for per-query debuggability.

## Downstream Impact

| Consumer | Field source | Change |
|----------|--------------|--------|
| `ExecutionMeta.confidence` | Agent metadata `<confidence>` | Previously from finalize LLM |
| `ExecutionMeta.grounding` | Agent metadata `<grounding>` | Previously from verify node |
| `ExecutionMeta.intent_label` | Agent metadata `<reasoning>` + heuristics | Previously from gate |
| SSE events | Tag stripped before emission | No change visible to frontend |

## Invariants

- Tag schema changes require spec amendment + `<final_answer_format>` prompt update + regex update + downstream consumer validation.
- The tag is end-of-message only in the happy path. The streaming filter must tolerate mid-message tags (treat as anomaly, strip, log).
- User-visible content must never contain raw `<agent_metadata>` — this is a hard invariant enforced by the streaming filter and covered by unit tests.
