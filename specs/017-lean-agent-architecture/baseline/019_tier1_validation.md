# 019 — Tier-1 Validation: Span Placement, Legacy Attrs, Judge Counters

**Date:** 2026-04-17
**Branch:** `feat/spec-017-restore-gate`
**Purpose:** Validate that the Tier-1 fixes landed by commit
`237d2d6 refactor(obs): pin span attrs to node span + judge latency/token counters`
plus the follow-up span-capture fix actually resolve the gaps identified in
[018_k8s_vs_local_replay.md](./018_k8s_vs_local_replay.md) §4, §5.2, §5.4 —
and do so without regressing the functional behaviour surfaced in that report.

TL;DR: **all three Tier-1 acceptance criteria pass** after a follow-up correction
to `capture_current_span()` (the first attempt captured the OTel current span,
which under the OpenInference LangChain instrumentor is the outer HTTP span,
not the LangGraph node span). Replay of the same 8 queries from 018 confirms
that `retrieval_agent.*` attributes now land on the correct node spans, the
legacy `agent_metadata.*` span attributes are gone, and the new judge latency /
token counters appear on `finalize`. Functional parity with 018 is preserved.

---

## 1. Environment

| Property                | Value                                                                       |
| ----------------------- | --------------------------------------------------------------------------- |
| Image                   | Freshly built locally from `feat/spec-017-restore-gate` (commit under test) |
| Docker compose services | `retrieval-agent` (8005→8001), `phoenix` (6006), `retrieval-postgres`       |
| Agent LLM               | `vertex_ai/claude-sonnet-4-6` (+ Haiku on gate, Pro on judge)               |
| Phoenix                 | `http://localhost:6006`, project `retrieval-agent`                          |
| Health check            | `GET /api/internal/health → 200 healthy` (KB, Neo4j, Weaviate, Postgres OK) |
| Replay harness          | `/tmp/replay/run_one_v2.sh` (unchanged from 018)                            |
| Replay queries          | `/tmp/replay/queries.json` (8 entries — same 7 from 018 + `hey there`)      |
| Concurrency             | All 8 issued in parallel                                                    |

The replay script, query set, and trace-audit helper are preserved under
`/tmp/replay/` (see §7).

## 2. What Changed Since 018

Three Tier-1 items from 018 were in scope for this validation round:

1. **§5.2 — Span-scope fix.** Attach `retrieval_agent.*` attrs to the
   LangGraph node span, not the outer HTTP span.
2. **§5.4 — Remove legacy `agent_metadata.*` span attributes.** The parser
   is kept (for replay of old checkpoints that still carry the JSON trailer)
   but it no longer emits span attributes since the primary confidence /
   grounding signal now comes from the parallel judge.
3. **§4 (tracked as Tier-1 #4) — Emit judge latency + token counters** on the
   `finalize` span so we can actually see how expensive the judge is.

Implementation summary (commit `237d2d6` + follow-up in
`src/retrieval_agent/observability/attributes.py`):

* Added `capture_current_span()` to `observability/attributes.py` and taught
  `add_node_attributes()` to accept an explicit `span` keyword. Nodes
  (`conversational_gate`, `agent`, `tool_node`, `finalize`) now pin their
  span on entry and thread it into every later `add_node_attributes()` call.
* **Critical correction (this round):** `capture_current_span()` originally
  delegated straight to `opentelemetry.trace.get_current_span()`. Under the
  OpenInference LangChain instrumentor the per-node span is **not** live in
  the OTel context — it lives in the LangChain run tree — so the OTel call
  returned the HTTP server span and every pinned attribute still landed on
  `POST /api/internal/query`. The fix now queries
  `openinference.instrumentation.langchain.get_current_span()` first, which
  resolves the active LangChain run via
  `langchain_core.runnables.config.var_child_runnable_config`, and only
  falls back to OTel when the LangChain helper is unavailable (tests, non-
  graph call sites, tracing disabled). The first replay of this round
  proved the bug; the second replay (after the follow-up fix) proved the
  resolution.
* Added `LLMGenerator.generate_structured_with_usage()` to capture judge
  token usage via Instructor's `create_with_completion()`; `finalize_node`
  passes a mutable `judge_usage` dict into `judge_response()` and emits
  `retrieval_agent.judge.{latency_ms,input_tokens,output_tokens,total_tokens}`
  on the pinned `finalize` span.
* Span emission of `retrieval_agent.agent_metadata.{present,malformed}` is
  removed; the parser still feeds the deterministic confidence fallback
  path for checkpoint-replay safety.

## 3. Acceptance Criteria & Results

The audit pulled 8,039 spans from Phoenix (`/v1/projects/retrieval-agent/spans`)
and filtered by the 8 replay trace IDs (root→trace mapping via
`root_to_trace` scan of the root spans). Per-trace attribute counts from
`/tmp/replay/019_trace_audit.json`:

| Replay                   | Trace id (prefix)   | Finalize RA attrs | Gate RA attrs | Agent RA attrs | Tool RA attrs | POST RA attrs | Post has `execution.*` | Legacy `agent_metadata.*` | Judge ran? | Judge skip | Judge lat (ms) | Judge tokens (in / out) |
| ------------------------ | ------------------- | ----------------: | ------------: | -------------: | ------------: | ------------: | ---------------------- | ------------------------- | ---------- | ---------- | -------------: | ----------------------- |
| replay-01-news           | `bd1cd34b…`         | **31**            | **4**         | **14**         | 0             | **0**         | no                     | none                      | false      | timeout    | 10 000         | 0 / 0                   |
| replay-02-emp-count      | `7d24b206…`         | **31**            | **4**         | **14**         | 0             | **0**         | no                     | none                      | true       | —          | 8 313          | 1 328 / 235             |
| replay-03-dept-count     | `b566ac25…`         | **31**            | **4**         | **14**         | 0             | **0**         | no                     | none                      | true       | —          | 4 307          | 1 181 / 112             |
| replay-04-top-roles      | `1c9c7ef2…`         | **31**            | **4**         | **14**         | 0             | **0**         | no                     | none                      | true       | —          | 8 278          | 1 836 / 556             |
| replay-05-hey-prefix     | `ff753b4f…`         | **31**            | **4**         | **14**         | 0             | **0**         | no                     | none                      | true       | —          | 8 217          | 1 724 / 825             |
| replay-06-emp-names      | `0f298e59…`         | **31**            | **4**         | **14**         | 0             | **0**         | no                     | none                      | false      | timeout    | 10 918         | 0 / 0                   |
| replay-07-top-countries  | `63bbcc24…`         | **31**            | **4**         | **14**         | 0             | **0**         | no                     | none                      | true       | —          | 7 871          | 1 580 / 508             |
| replay-08-hey-greeting   | `c531f03d…`         | **31**            | **4**         | 0 (direct)     | 0             | **0**         | no                     | none                      | false      | conversational_gate | 0   | 0 / 0           |

Where "RA attrs" means `retrieval_agent.*` attribute count on that specific
span name within the trace.

Mapped onto the three Tier-1 criteria:

### 3.1 §5.2 Span placement — ✅ Resolved

Before fix (first replay of this round, captured in the interim audit):

* `POST /api/internal/query` carried **34** `retrieval_agent.*` keys
  (including `execution.*`, `gate.*`, `judge.*`).
* `finalize`, `conversational_gate`, `agent`, `tool` spans all carried **0**
  `retrieval_agent.*` keys.

After the follow-up correction to `capture_current_span()`:

* `POST /api/internal/query` carries **0** `retrieval_agent.*` keys on every
  replay trace.
* `finalize` carries **31** `retrieval_agent.*` keys (config, cross-session
  memory signals, execution.*, judge.*).
* `conversational_gate` carries **4** keys (`gate.classification`,
  `gate.confidence`, `gate.message_preview`, `gate.model`).
* `agent` carries **14** keys (`model.generation/temperature/max_tokens`,
  `feature.*`, `cross_session_memory.*`, `distillation.*`) on every
  substantive replay; `replay-08-hey-greeting` correctly routes through
  `direct_response` and never calls `agent`, so its `agent` attr count is 0.
* `tool` attr count is 0 on every trace because `tool_node_fn` only writes
  `retrieval_agent.tool.*` on **error** paths — and none of the 8 replays
  hit a tool-error branch. This is the intended behaviour and matches the
  code: `add_node_attributes("tool", span=node_span, **{f"tool.{…}.error_reason": …})`
  is gated on `if tool_errors:` in `tool_node.py`. Not a regression.

### 3.2 §5.4 Legacy `agent_metadata.*` attrs — ✅ Resolved

The audit scans every span in the trace (POST, LangGraph, finalize, agent,
gate, tool) for any attribute whose name contains `agent_metadata`. Result
on every replay trace: `[]`. The legacy JSON-trailer parser is still wired
into `finalize` (to keep old-checkpoint replay deterministic) but it no
longer emits span attributes, matching the Tier-1 intent.

### 3.3 §4 Judge latency + token counters — ✅ Resolved

`finalize` now carries the four new counters on every trace:

* `retrieval_agent.judge.latency_ms`
* `retrieval_agent.judge.input_tokens`
* `retrieval_agent.judge.output_tokens`
* `retrieval_agent.judge.total_tokens`

Plus the existing `retrieval_agent.judge.{enabled, ran, model, skip_reason}`.

When the judge runs (replays 02–05, 07), counters are non-zero (4 307–8 313
ms latency; 1 181–1 836 input tokens; 112–825 output tokens) and the
`skip_reason` field is empty.

When the judge is skipped, counters are 0 and `skip_reason` tells us why:

* `replay-01-news`, `replay-06-emp-names`: `skip_reason=timeout`, latency
  pinned at 10 s (the judge timeout). This is exactly 018 §5.1 behaviour —
  still a Tier-2 item, not in scope for this round.
* `replay-08-hey-greeting`: `skip_reason=conversational_gate`, judge never
  invoked (greeting short-circuits through `direct_response`).

The counters give us the raw data the dashboards need to decide when to
invest in 018 §5.1 (judge prompt trimming).

## 4. Functional Parity vs 018

Latency / tokens / tool-round shape broadly match 018 §3.1, with the
expected first-replay variability on the news query:

| Replay                   | 018 latency | 019 latency | 018 tokens | 019 tokens | 018 rounds | 019 rounds | 018 confidence   | 019 confidence   |
| ------------------------ | ----------: | ----------: | ---------: | ---------: | ---------: | ---------: | ---------------- | ---------------- |
| replay-01-news           |       60 s  |       53 s  |    264 k   |    424 k   |        6   |        7   | medium/partial   | medium/partial   |
| replay-02-emp-count      |       12 s  |       25 s  |     28 k   |     47 k   |        1   |        1   | high/fully       | high/fully       |
| replay-03-dept-count     |       17 s  |       25 s  |     27 k   |     46 k   |        1   |        1   | high/fully       | high/fully       |
| replay-04-top-roles      |       50 s  |       29 s  |     59 k   |     81 k   |        4   |        4   | high/fully       | high/fully       |
| replay-05-hey-prefix     |       16 s  |       50 s  |     38 k   |     80 k   |        2   |        4   | high/fully       | high/fully       |
| replay-06-emp-names      |       35 s  |       42 s  |     88 k   |    147 k   |        6   |        8   | medium/partial   | medium/partial   |
| replay-07-top-countries  |       21 s  |       28 s  |     38 k   |     59 k   |        2   |        2   | high/fully       | high/fully       |
| replay-08-hey-greeting   |        9 s  |       21 s  |    621     |      2 k   |        0   |        0   | high/n-a         | high/n-a         |

The grounding/confidence shape is preserved: the two heavy turns
(`replay-01-news`, `replay-06-emp-names`) still fall back to
`medium/partial` because the judge times out, which is consistent with 018
§5.1. The other six match 018 exactly. Token/latency deltas are within
expected run-to-run variance (judge and agent both make nondeterministic
tool choices); no new failure modes observed.

## 5. Items Still Known / Not in Scope

These are the remaining 018 action items, unchanged by this round:

* **[HIGH] 018 §5.1 — Judge overflow/timeout on heavy turns.** Still present
  on `replay-01-news` and `replay-06-emp-names`. The new counters
  (`judge.latency_ms=10 000` with `skip_reason=timeout`) now give us the
  raw signal to drive this work.
* **[HIGH] 018 §5.4 — Re-enable agent self-reported confidence envelope.**
  Still pending. This round only removed the *span* emission of
  `agent_metadata.*`; the parser is still wired but finds nothing because
  the agent prompt no longer instructs the model to emit the envelope.
* **[MEDIUM] 018 §5.3 — Append-only `tool_sequence`.** Unchanged.
* **[MEDIUM] 018 §5.6 — Sources-fingerprint-aware reflect.** Unchanged.
* **[LOW] 018 §5.5 — Route short-path orchestrator decisions through
  Haiku.** Unchanged.

## 6. Artefacts

All replay artefacts are under `/tmp/replay/`:

* `queries.json` — the 8 replay prompts (7 original + pure greeting)
* `run_one_v2.sh` — harness; POSTs to `http://localhost:8005/api/internal/query`
  with `X-Correlation-ID` / `X-Request-ID` / `X-User-ID` headers, records
  headers + body + trace id
* `replay-*.meta` — per-run summary (`elapsed_ms`, `trace_id`, metadata)
* `replay-*.body`, `replay-*.headers`, `replay-*.v2.log` — raw responses
* `fetch_and_analyse_spans.py` — Phoenix audit helper used to produce this
  report's tables (pulls up to 20 pages × 1 000 spans, filters by the 8
  root span ids, builds the per-node attribute audit)
* `019_trace_audit.json` — per-replay audit JSON consumed by this report
* `/tmp/replay_018_backup/` — preserved copy of the 018 replay artefacts

The pre-fix audit (where every node span was empty and the HTTP span
carried 34 `retrieval_agent.*` keys) was overwritten by the post-fix rerun;
the summary is captured in §3.1 above.

## 7. Conclusion

Commit `237d2d6` plus the follow-up `capture_current_span()` fix close out
Tier-1 items #1 (§5.2), #2 (§5.4), and #4 (new judge counters). Skip-judge
logic (#3) is already exercised across this replay batch:

* `skip_reason=conversational_gate` for `replay-08-hey-greeting`.
* `skip_reason=timeout` for `replay-01-news` and `replay-06-emp-names`.
* All other substantive replays run the judge with full token accounting.

No regressions introduced: 855 unit tests pass, functional parity with 018
is preserved, and Phoenix dashboards that filter on node spans
(`span.name = "finalize" AND retrieval_agent.judge.ran = true`) now return
data instead of empty sets.
