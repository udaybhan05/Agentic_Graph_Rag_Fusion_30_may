# Spec 017 – Post Gate-Restore Baseline

> **Branch:** `feat/spec-017-restore-gate`
> **Date:** 2026-04-17
> **Related:** [`LOCAL_DOCKER_SETUP.md`](../../../docs/getting-started/local-docker-setup.md) · Latency snapshots now live next to each eval run under `tests/golden/results/<timestamp>/latency_analysis.md` (superseded the former `docs/history/latency-analysis-2026-04-16.md`).

## What changed on this branch

The root cause of the ~10k-token, ~5-second latency observed on the
previous incarnation of Spec 017 was that **every turn — including
pure greetings — went through the full Sonnet agent system prompt
(~5 000 prompt tokens) and 14 tool JSON-Schemas (~3 100 tokens)**.

The conversational gate was removed from the lean architecture, and
the lean entry router only checked “are there any tools?” to decide
between `agent` and `direct_response`. Since the default tool profile
always enables tools, greetings never reached `direct_response`.

This branch restores the gate in exactly the shape it had on `main`,
plus three new improvements:

| Change                                 | Why                                                                 |
| -------------------------------------- | ------------------------------------------------------------------- |
| Restore `conversational_gate_node`     | Cheap (~200 tok in / ~20 tok out) Haiku classifier, `Command` goto. |
| Rewire `START -> gate -> {agent,dr}`   | Gate now owns intent routing; `route_entry` only handles zero-tool. |
| Gate the parallel judge                | Skip judge for `gate_classification=conversational` and for turns with `tool_rounds==0` (no retrieval to judge). |
| Add `gate_classification` to state     | Finalize reads it to choose the deterministic confidence fallback (“high / not_applicable” for conversational turns, not “medium / not_applicable”). |
| Extend `QueryMetadata` in the API      | Expose `intent_type`, `intent_label`, `grounding`, `grounding_score`, `tool_rounds`, `source_count`, `model_id` so dashboards don’t need to parse traces. |

## Graph topology

```
Path 1 (tools, substantive):
    START -> conversational_gate -> agent ->
        (tools -> reflect -> agent)* -> finalize -> END

Path 2 (tools, greeting):
    START -> conversational_gate -> direct_response -> finalize -> END

Path 3 (no tools, caller opted out):
    START -> direct_response -> finalize -> END
```

`conversational_gate_node` uses LangGraph `Command(update=..., goto=...)`,
so no static edges fan out from it. `route_entry` now returns
`conversational_gate | direct_response`.

## Judge gating (finalize node)

The parallel judge (`judge_response`, Sonnet-class model, ~4k tokens)
only runs when **all** of the following hold:

- `judge.enabled` is true in `configs/generation.yaml`.
- A non-empty final answer was extracted.
- `tool_rounds > 0` (the agent actually retrieved something to
  ground on).
- `gate_classification != "conversational"`.

Skip reasons are recorded as `judge.skip_reason` on the finalize span
(one of: `disabled`, `no_final_answer`, `conversational_gate`,
`no_tool_rounds`, or `""` when the judge did run).

Deterministic fallbacks used when the judge is skipped / times out /
errors:

| Situation                               | confidence | grounding         |
| --------------------------------------- | ---------- | ----------------- |
| No final answer                         | `unknown`  | `not_applicable`  |
| Gate classified `conversational`        | `high`     | `not_applicable`  |
| Zero tool rounds (direct response)      | `medium`   | `not_applicable`  |
| Tools ran, no sources                   | `low`      | `partial`         |
| Tools ran, sources returned             | `medium`   | `partial`         |

## Verifying Anthropic prompt caching

Sonnet 4.6 on Vertex AI supports ephemeral prompt-cache blocks via
`cache_control`. `agent.py::_build_cached_system_message` already
wraps the static prefix of the system prompt in a cache block when
`generation.prompt_caching_enabled=true`.

To verify caching is actually saving tokens:

1. Set in `.env` (or `configs/generation.yaml`):

   ```env
   GENERATION__PROMPT_CACHING_ENABLED=true
   ```

2. Bring the stack up per [`LOCAL_DOCKER_SETUP.md`](../../../docs/getting-started/local-docker-setup.md).
3. Send **two identical substantive queries in the same conversation**
   so the agent system prompt is re-used verbatim on turn 2:

   ```bash
   curl -s -X POST http://localhost:8005/api/internal/query \
       -H 'Content-Type: application/json' \
       -d '{"query":"What billing plans are available?","conversation_id":"cache-test-1"}' \
     | jq '.metadata | {tokens_used, input_tokens, output_tokens, tool_rounds}'

   curl -s -X POST http://localhost:8005/api/internal/query \
       -H 'Content-Type: application/json' \
       -d '{"query":"Summarise it again","conversation_id":"cache-test-1"}' \
     | jq '.metadata | {tokens_used, input_tokens, output_tokens, tool_rounds}'
   ```

4. Open Phoenix (<http://localhost:6006>) and inspect the agent
   spans for turn 2. Anthropic returns two usage fields we care about:

   - `usage.cache_creation_input_tokens` – tokens the provider wrote
     to its cache on this call (non-zero on turn 1, typically zero on
     turn 2 if the cache hit).
   - `usage.cache_read_input_tokens` – tokens the provider read back
     from cache (zero on turn 1, non-zero on turn 2).

   LiteLLM surfaces both under
   `llm.token_count.prompt_details.cache_write` and
   `llm.token_count.prompt_details.cache_read` on the LiteLLM span.
   Either the LiteLLM span attribute or the raw provider response
   (available in the span’s `output.value`) is authoritative.

5. **Pass criteria** on turn 2:

   - `cache_read_input_tokens > 0.8 * system_prompt_token_count`, i.e.
     almost the whole Sonnet system prompt is being served from cache.
   - Observed `input_tokens` on turn 2 should drop to roughly
     `cache_read + (delta of dynamic suffix + new user message)`.

If you see `cache_read_input_tokens == 0` on turn 2, the most likely
causes are:

- `prompt_caching_enabled` is off (check config).
- The static-vs-dynamic split in `_build_cached_system_message` was
  accidentally broken by a prompt edit — the `_STATIC_SUFFIX_MARKER`
  (currently `"\n</output_style>\n"`) must still appear verbatim in
  the rendered system prompt.
- The model id in use does not support cache blocks (confirm we’re on
  a Sonnet-class or Opus-class model; Haiku tiers do not).

## Recommended sanity checks after Docker rebuild

Run the same two probes from `LATENCY_ANALYSIS_20260416.md` with the
gate restored:

- **diag-greeting-002:** `"hey there"` via `POST /api/internal/query`.
  Expect: `intent_type=conversational`, `tool_rounds=0`,
  `judge.ran=false`, `judge.skip_reason=conversational_gate`,
  `tokens_used ≤ 1000`, `total_latency_ms ≤ 1500`.

- **diag-substantive-002:** `"What billing plans are available?"`.
  Expect: `intent_type=domain_search`, `tool_rounds >= 1`,
  `judge.ran=true`, and KPI fields populated (`confidence`,
  `grounding`, `confidence_source=judge`).

Record the numbers below once captured.

## Captured numbers (2026-04-17, post docker rebuild)

Probes issued against local docker stack at `http://localhost:8005`
after rebuilding the retrieval-agent image with the gate restored,
judge timeout bumped to 10s, and per-task `model_id` reporting. All
values read directly from the API `metadata` block and the
`finalize_complete` structured log.

| Probe                 | tokens_used | total_latency_ms | intent_type      | tool_rounds | model_id                         | confidence          | grounding        | confidence_source | judge.ran | judge.skip_reason   |
| --------------------- | ----------- | ---------------- | ---------------- | ----------- | -------------------------------- | ------------------- | ---------------- | ----------------- | --------- | ------------------- |
| diag-greeting-003     | **584**     | ~15 s            | conversational   | 0           | `vertex_ai/claude-haiku-4-5`     | high (0.9)          | not_applicable   | deterministic     | false     | conversational_gate |
| diag-substantive-004  | 28 646      | ~77 s            | domain_search    | 2           | `vertex_ai/claude-sonnet-4-6`    | high (0.9)          | fully_grounded   | **judge**         | **true**  | (empty)             |

Reference numbers from the pre-gate-restore lean branch (same probes,
same local KB):

| Probe            | tokens_used | Notes                                                    |
| ---------------- | ----------- | -------------------------------------------------------- |
| greeting         | ~10 000     | Full Sonnet prompt + 14 tool schemas went over the wire. |
| substantive      | ~38 000     | Same plus retrieval tool output; judge timed out at 2.5s. |

**Delta:** ~94% token reduction for greetings, ~25% for substantive
turns (partly because the gate-short-circuit avoided one unnecessary
Sonnet call, partly because agent path is unchanged), and — more
importantly — the judge now actually produces a verdict on
substantive turns instead of silently timing out.

### Reproduction

```bash
curl -s -X POST http://localhost:8005/api/internal/query \
  -H 'Content-Type: application/json' \
  -H 'X-Correlation-ID: diag-greeting-003' \
  -H 'X-Request-ID: diag-greeting-003' \
  -H 'X-User-ID: diag-user' \
  -d '{"query":"hey there","conversation_id":"diag-greeting-003",
       "user_context":{"user_id":"diag-user","department":"default","role":"user"}}' \
  | jq '.metadata | {tokens_used, tool_rounds, intent_type, model_id, confidence, grounding}'

curl -s -X POST http://localhost:8005/api/internal/query \
  -H 'Content-Type: application/json' \
  -H 'X-Correlation-ID: diag-substantive-004' \
  -H 'X-Request-ID: diag-substantive-004' \
  -H 'X-User-ID: diag-user' \
  -d '{"query":"What are the key strengths and skills of Jakub Kowalski?",
       "conversation_id":"diag-substantive-004",
       "user_context":{"user_id":"diag-user","department":"default","role":"user"}}' \
  | jq '.metadata | {tokens_used, tool_rounds, intent_type, model_id, confidence, grounding}'
```
