# Analytics: Conversational Intent Classification

**Created:** 2026-03-18
**Last Updated:** 2026-03-18

## Overview

Messages classified by the conversational gate as greetings, farewells, or pure pleasantries now carry a dedicated `intent_type="conversational"` in the `execution_meta` object returned with every response. This document describes the new field values and how the frontend should handle them.

```mermaid
flowchart LR
    Msg["User message"] --> Gate{"conversational_gate / LLM classify · threshold = 0.7"}
    Gate -->|substantive| Agent["Agent LLM + tools"]
    Gate -->|conversational| Direct["direct_response LLM"]
    Agent --> Fin[finalize]
    Direct --> Fin
    Fin --> Meta["execution_meta / intent_type · confidence · …"]

    Meta -->|substantive| M1["confidence ∈ low·medium·high · score 0.0–1.0"]
    Meta -->|conversational| M2["confidence = not_applicable · score omitted"]

    style Gate fill:#1e40af,color:#fff,stroke:#1e3a8a
    style Agent fill:#ea580c,color:#fff,stroke:#9a3412
    style Direct fill:#059669,color:#fff,stroke:#064e3b
    style M1 fill:#eff6ff,stroke:#2563eb,color:#1e3a5f
    style M2 fill:#fef3c7,stroke:#d97706,color:#78350f
```

## New Field Values

### `execution_meta` on Conversational Messages

| Field               | Value              | Description                                                         |
|---------------------|--------------------|---------------------------------------------------------------------|
| `intent_type`       | `"conversational"` | Set when the gate classifies the message as a pure greeting/pleasantry. |
| `intent_label`      | `"Conversational"` | Human-readable label for display.                                   |
| `confidence`        | `"not_applicable"` | No retrieval occurred, so grounding confidence is not meaningful.    |
| `confidence_score`  | `null` (absent)    | Field is omitted entirely — not `0.0`.                              |
| `confidence_reason` | `"Conversational message — confidence assessment not applicable"` | Explains why confidence was skipped. |

### `gate_classification` State Field

The `gate_classification` field in graph state records the raw gate decision:

| Value             | Meaning                                                         |
|-------------------|-----------------------------------------------------------------|
| `"conversational"` | Pure greeting/pleasantry with no information need.             |
| `"substantive"`    | Anything with an information need or context-dependent follow-up. |
| `null`             | Gate was not reached (e.g. message entered via a different path). |

## When `intent_type="conversational"` Appears

The conversational gate runs as the first node in the LangGraph workflow. It uses a lightweight LLM call to classify the user's message:

1. **Pure greetings** — "Hello", "Thanks!", "Goodbye", "How are you?" → `conversational`
2. **Context-dependent follow-ups** — "Yes", "Tell me more", "What about Denmark?" → `substantive` (not gated)
3. **Mixed messages** — "Hey, what are the rates?" → `substantive` (not gated)

The gate has a confidence threshold of **0.7**. If the LLM classifies a message as `conversational` but with confidence below 0.7, it falls through to the full agent pipeline as a safety measure.

## Frontend Handling Recommendations

### Display

- Treat `intent_type="conversational"` as a known, expected category — not an error or missing state.
- Display "Conversational" as the intent label where intent is shown.

### Confidence Charts and Distributions

- **Exclude** messages with `confidence="not_applicable"` from confidence distribution charts and averages. They did not go through retrieval, so including them would skew aggregate confidence metrics.
- Filter criterion: `execution_meta.confidence !== "not_applicable"`.

### Source Indicators

- Conversational messages have zero sources (`source_count=0`). This is expected behavior, not a failure state.
- Do not show "no sources found" warnings for conversational messages.

### Latency Metrics

- Conversational messages are significantly faster (typically <500ms) because they skip the full agent pipeline. Consider filtering or segmenting them in latency dashboards.

## Example Response Shape

```json
{
  "execution_meta": {
    "intent_type": "conversational",
    "intent_label": "Conversational",
    "confidence": "not_applicable",
    "confidence_reason": "Conversational message — confidence assessment not applicable",
    "total_latency_ms": 245,
    "tool_rounds": 0,
    "source_count": 0,
    "model_id": "vertex_ai/claude-haiku-4-5",
    "model_display_name": "Claude Haiku 4 5"
  }
}
```

For comparison, a substantive message includes a numeric `confidence_score`:

```json
{
  "execution_meta": {
    "intent_type": "domain_search",
    "intent_label": "Rate Explorer",
    "confidence": "high",
    "confidence_score": 0.92,
    "confidence_reason": "Strong evidence from multiple sources.",
    "total_latency_ms": 3450,
    "tool_rounds": 2,
    "source_count": 8
  }
}
```
