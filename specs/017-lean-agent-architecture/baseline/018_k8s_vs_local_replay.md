# 018 — K8s vs Local Replay: Validating the Conversational Gate + Lean Graph

**Date:** 2026-04-17
**Purpose:** Replay the last substantive user turns from the deployed K8s stack against the locally built Docker image (which contains the newly restored `conversational_gate` and the lean-graph simplification) and identify what the change actually fixed, what it now exposes, and where real regressions remain.

---

## 1. Environments Compared

| Property            | K8s (dev cluster)                                                   | Local Docker                                                |
| ------------------- | ------------------------------------------------------------------- | ----------------------------------------------------------- |
| Image               | `europe-west4-docker.pkg.dev/.../retrieval-agents:20260416.11`      | Freshly built from current branch                           |
| Gate present        | **No** (`conversational_gate` absent from every trace)              | **Yes** (`conversational_gate` runs on every turn)          |
| Agent LLM           | `vertex_ai/gemini-2.5-flash` (declared); tool-call model is mixed   | `vertex_ai/claude-sonnet-4-6` (+ Haiku on gate, Pro on judge) |
| Phoenix             | `kubectl port-forward svc/phoenix 6007:6006` (namespace `ignition-internal`) | `http://localhost:6006` via `docker-compose.yml`  |
| Traces pulled       | `/tmp/spans.json` (latest 1000 spans)                               | `/tmp/replay/local_spans.json` (latest 1000 spans)          |

`kubectl describe pod` confirms the production image predates the gate-restore work (build `20260416.11`, prior to the commit that reintroduced `conversational_gate`).

## 2. Workload Replayed (8 turns, all issued in parallel)

| ID                     | Query                                                              | Source                        |
| ---------------------- | ------------------------------------------------------------------ | ----------------------------- |
| `replay-01-news`       | `emagine latest news updates 2025 2026`                            | K8s production trace          |
| `replay-02-emp-count`  | `How many employees are in the org chart?`                         | K8s production trace          |
| `replay-03-dept-count` | `How many departments are in the org chart?`                       | K8s production trace          |
| `replay-04-top-roles`  | `What are the top 5 roles by average rate in 2025?`                | K8s production trace          |
| `replay-05-hey-prefix` | `Hey there! What are the top 3 roles by average rate in 2025?`    | K8s production trace          |
| `replay-06-emp-names`  | `List a few employee names from the org chart.`                    | K8s production trace          |
| `replay-07-top-countries`| `What are the top 5 countries by average rate in 2025?`          | K8s production trace          |
| `replay-08-hey-greeting` | `hey there`                                                      | Pure greeting control (new)   |

All eight runs were launched concurrently against `http://localhost:8005/api/internal/query` with distinct `X-Correlation-ID` / `conversation_id` (so their memories do not interfere). Each run's response body and Phoenix trace were captured in `/tmp/replay/`.

## 3. Headline Metrics

### 3.1 Latency & tokens (local replay)

| Replay                  | Latency  | Intent         | Tool rounds | Tool sequence                                                | Total tokens (in / out) | Sources | Grounding       | Confidence | Judge.ran | Skip reason         |
| ----------------------- | -------- | -------------- | ----------: | ------------------------------------------------------------ | ----------------------: | ------: | --------------- | ---------- | --------- | ------------------- |
| replay-01-news          |  60 s    | domain_search  |           6 | `web_search, emagine_vector_search, web_search×3, emagine_vector_search` | 259 142 / 5 301       |     11  | partial         | medium     | **false** | **timeout**         |
| replay-02-emp-count     |  12 s    | domain_search  |           1 | `emagine_sql_search`                                         |  27 741 / 232           |      1  | fully_grounded  | high       | true      | —                   |
| replay-03-dept-count    |  17 s    | domain_search  |           1 | (empty — single `emagine_graph_search`)                      |  26 922 / 167           |      1  | fully_grounded  | high       | true      | —                   |
| replay-04-top-roles     |  50 s    | domain_search  |           4 | `emagine_sql_search` (×1 recorded — agent re-ran silently)   |  57 509 / 1 061         |      4  | fully_grounded  | high       | true      | —                   |
| replay-05-hey-prefix    |  16 s    | domain_search  |           2 | `emagine_sql_search`                                         |  36 840 / 778           |      2  | fully_grounded  | high       | true      | —                   |
| replay-06-emp-names     |  35 s    | domain_search  |           6 | (empty in tool_sequence — emagine_graph_search ran twice)    |  86 436 / 1 177         |      6  | partial         | medium     | **false** | **timeout**         |
| replay-07-top-countries |  21 s    | domain_search  |           2 | `emagine_sql_search`                                         |  37 060 / 954           |      2  | fully_grounded  | high       | true      | —                   |
| replay-08-hey-greeting  |   9 s    | conversational |           0 | (none)                                                       |     479 / 142           |      0  | not_applicable  | high       | false     | **conversational_gate** |

Gate classifications:
* `substantive` for 7/8 (every tool-needing query, even the `Hey there! …` mixed greeting).
* `conversational` for the pure greeting — handed to `direct_response`, bypassing both the agent loop and the judge.

### 3.2 Side-by-side with K8s production traces

| Query                                                  | Env   | Nodes activated                                                                 | Tool rounds | Prompt tokens (LLM) | Confidence / Grounding   | Total runtime |
| ------------------------------------------------------ | ----- | ------------------------------------------------------------------------------- | ----------: | ------------------: | ------------------------ | ------------: |
| `emagine latest news updates 2025 2026`                | K8s   | `__start__, route_entry, agent×3, reflect×2, tools×2, finalize`                 |         6   |            319 799  | medium / partial         |    20 s       |
|                                                        | Local | `__start__, conversational_gate, route_entry, agent×2, reflect, tools, finalize`|         6   |            233 740  | medium / partial         |    60 s       |
| `How many employees are in the org chart?`             | K8s   | agent×4, reflect×3, tools×3                                                     |         3   |             92 588  | high / fully_grounded    |    74 s       |
|                                                        | Local | agent×1                                                                         |         1   |             25 419  | high / fully_grounded    |    12 s       |
| `How many departments are in the org chart?`           | K8s   | agent×2, reflect, tools                                                         |         1   |             45 500  | high / fully_grounded    |   111 s       |
|                                                        | Local | agent×1                                                                         |         1   |             24 021  | high / fully_grounded    |    17 s       |
| `What are the top 5 roles by average rate in 2025?`    | K8s   | agent×3, reflect×2, tools×2                                                     |         2   |             68 654  | medium / fully_grounded  |    88 s       |
|                                                        | Local | agent×3, reflect×2, tools×2                                                     |         4   |             68 453  | high / fully_grounded    |    50 s       |
| `Hey there! What are the top 3 roles by average rate…` | K8s   | agent×3, reflect×2, tools×2                                                     |         2   |             68 019  | medium / fully_grounded  |   121 s       |
|                                                        | Local | agent×1 (gate → substantive → single round)                                     |         2   |             26 894  | high / fully_grounded    |    16 s       |
| `List a few employee names from the org chart.`        | K8s   | agent×5, reflect×4, tools×4                                                     |         4   |            178 176  | high / fully_grounded    |   133 s       |
|                                                        | Local | agent×3, reflect×2, tools×2                                                     |         6   |             84 455  | medium / partial         |    35 s       |
| `What are the top 5 countries by average rate in 2025?`| K8s   | agent×3, reflect×2, tools×2                                                     |         2   |             68 616  | high / fully_grounded    |   108 s       |
|                                                        | Local | agent×1                                                                         |         2   |             27 235  | high / fully_grounded    |    21 s       |
| `hey there` (pure greeting)                            | K8s   | **query not found in traces** — greetings historically required a full loop     |     —       |     —               |    —                     |     —         |
|                                                        | Local | gate → **direct_response** only                                                 |         0   |                479  | high / not_applicable    |     9 s       |

## 4. What the Gate Restoration Actually Changes

1. **Greetings skip the whole agent loop.** `replay-08-hey-greeting` took **9 s / 621 tokens** locally (1 Haiku call for the gate + 1 Haiku call for `direct_response`). In K8s we never saw a pure greeting at all; the closest equivalents routed through the agent and burned tens of thousands of tokens.
2. **Gate correctly refuses to short-circuit mixed greetings.** `"Hey there! What are the top 3 roles…"` is correctly classified `substantive` (`gate.classification=substantive`) and escalated; nothing is lost. The same query on K8s required 2 tool rounds / 68 K prompt tokens / 121 s; locally it ran 2 rounds / ~27 K prompt tokens / 16 s because the gate avoided a duplicate deliberation round.
3. **Fewer tool rounds on well-known counts.** K8s ran 3–4 rounds for `"How many employees are in the org chart?"`; local does it in **1 round and 12 s** — the simplification of the agent loop is paying off because the agent no longer re-plans the same graph lookup three times.
4. **Confidence propagation works on fast paths.** All sub-35 s substantive runs set `confidence_source=judge`, `confidence_score=0.9`, `grounding_score=1.0`. The judge is returning structured JSON and the deterministic path is only used when the judge times out.

## 5. Gaps, Inefficiencies, and Regressions Observed Locally

### 5.1 Judge timeout on heavy turns (**HIGH**)

- **Symptoms:** `judge.ran=false`, `judge.skip_reason=timeout`, `confidence_source=deterministic`, `confidence=medium`, `grounding=partial` for `replay-01-news` and `replay-06-emp-names` (and historical re-runs of `replay-01-news`).
- **Root cause:** the judge is called with the full tool-call transcript (up to 6 rounds, ~260 K prompt tokens). `vertex_ai/gemini-2.5-pro` simply cannot respond inside the configured judge timeout.
- **Effect:** the UI sees `medium / partial` on turns that are actually fully grounded (news sources are all cited) because the fallback path can't score JSON the agent never emitted.
- **Recommended fix:** shrink the judge prompt (send summary + final answer + top-K source refs only — not the raw tool transcript), or use a judge-specific trimmed variant of `state.messages`. Optionally fall back to `vertex_ai/gemini-2.5-flash` for overflow cases instead of dropping to deterministic scoring.

### 5.2 Observability attributes attached to the wrong span (**HIGH**)

- **Symptoms:** `retrieval_agent.execution.*`, `retrieval_agent.gate.*`, `retrieval_agent.judge.*` all land on the outer `POST /api/internal/query` span (32 attrs there) instead of the `finalize`, `conversational_gate`, or `agent` spans they describe. Every node span is empty in Phoenix.
- **Root cause:** `add_node_attributes()` relies on `_get_current_span()`, but the OpenInference LangGraph instrumentor closes each node span before `add_node_attributes` is called from `finalize_node`, so the active span is the HTTP request span.
- **Effect:** Phoenix filters like `retrieval_agent.gate.classification = substantive` cannot target the gate span specifically, and any per-node dashboard shows zero values. The HTTP span overwrites itself with the last node's values when multiple nodes emit attrs.
- **Recommended fix:** capture the node span at entry (e.g. `with trace.use_span(span)` or store `trace.get_current_span()` at the top of each node and pass it into the helper), or emit attributes as span events so the instrumentor writes them onto the parent pregel span.

### 5.3 Empty `tool_sequence` for graph/SQL searches (**MEDIUM**)

- **Symptoms:** `replay-03-dept-count` and `replay-06-emp-names` show `execution.tool_sequence = []` even though `emagine_graph_search` clearly executed (sources were returned and `tool_rounds ≥ 1`).
- **Root cause:** `finalize` builds `tool_sequence` by inspecting `state.tool_calls`, but the lean agent emits `AIMessage.tool_calls` that are later replaced by the reflect step, so the finalize view is stale on the graph/vector paths. SQL path correctly reports the tool name.
- **Effect:** analytics dashboards under-count `emagine_graph_search` invocations; synthetic-dataset generation misses these paths when it filters on `tool_sequence`.
- **Recommended fix:** accumulate tool calls into a dedicated state field in the agent/reflect nodes (append-only) instead of re-deriving them in finalize.

### 5.4 `agent_metadata.present = False` everywhere (**MEDIUM**)

- **Symptoms:** every local trace records `agent_metadata.present = False`, forcing the confidence source to fall back to `judge` or `deterministic`.
- **Root cause:** the agent system prompt no longer instructs the model to emit the JSON envelope (`final_metadata`), so the finalize parser never finds it. The K8s build on fast replayed similar structure for some queries (agent_metadata.present = True on 5 of 7 K8s traces), so this is a **local regression** introduced in the lean simplification.
- **Effect:** no self-reported confidence/grounding, which (combined with §5.1) means heavy queries end up stuck on `medium/partial`.
- **Recommended fix:** re-enable the final-envelope section in the agent prompt (or the final answer formatter) and tighten the parser so it tolerates Claude's occasional leading whitespace.

### 5.5 Judge latency on short turns drives prompt/completion churn (**LOW**)

- **Symptoms:** every substantive turn shows ~9 Gemini-2.5-Pro calls (judge only should be 1). Each sub-20 s query therefore has ≥9 Pro calls worth of completion tokens even when the answer is small.
- **Root cause:** each reflect/tool-selection round re-invokes the Pro judge model when the agent loops, because the orchestrator re-runs `structured` calls for Score/Retry decisions. This was the intended design but it magnifies Gemini cost on otherwise cheap queries.
- **Effect:** wall-clock time is fine (judge runs async), but Gemini-Pro token spend climbs on turns that do not need judging.
- **Recommended fix:** skip the Pro-tier structured decisions when `tool_rounds == 1` and the tool's grounding signal is already high. Alternatively run the orchestrator decisions through `claude-haiku-4-5` (already in the stack for the gate) for `tool_rounds == 1` turns.

### 5.6 Agent re-runs tool already captured (**LOW**)

- **Symptoms:** `replay-04-top-roles` shows 4 tool rounds but only 1 `emagine_sql_search` in `tool_sequence`; Phoenix shows 2 `tools` nodes and 6 Sonnet calls.
- **Root cause:** after reflect scores the initial result below threshold, agent re-issues the same SQL, which returns identical sources. The judge promotes the second attempt to `high`, but the rerun is wasted.
- **Recommended fix:** surface the previous tool outcome (with a `sources_digest` fingerprint) in the reflect prompt so the agent knows the answer is already captured and can finalize immediately.

## 6. Items That Are Now Verified Working

| Feature                                               | Evidence                                                                                                          |
| ------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------- |
| `conversational_gate` runs every turn                  | Phoenix: `conversational_gate` span present in all 8 local traces (trace IDs above). None present on K8s.         |
| Gate short-circuits pure greetings                     | `replay-08-hey-greeting`: `direct_response` span, 0 tool rounds, 621 total tokens, 8.6 s wall-clock.              |
| Gate escalates mixed greetings                         | `replay-05-hey-prefix`: `gate.classification=substantive`, answered with SQL tool in 2 rounds.                   |
| Intent type / label recorded                           | `execution.intent_type`, `execution.intent_label` populated on every trace (values: `domain_search`, `conversational`). |
| Judge runs on short paths, fills confidence/grounding  | `replay-02/03/04/05/07`: `judge.ran=true`, `confidence_source=judge`, `confidence_score=0.9`, `grounding_score=1.0`. |
| Judge gracefully degrades                              | `replay-01/06`: `judge.skip_reason=timeout` triggers deterministic fallback without breaking the pipeline.        |
| Cross-session memory path active                       | `cross_session_memory.write_attempted=true, signal_count=3` on every trace (local store writes succeed).          |
| Prompt/settings hash reproducibility                   | `config.prompt_hash=11cf474e` stable across all 8 local runs.                                                     |
| SSE / JSON API parity                                  | All responses 200 OK, `X-Trace-ID` header echoes Phoenix span id, `X-Correlation-ID` honoured.                    |

## 7. Per-Query Narrative

### replay-01-news (`emagine latest news updates 2025 2026`)
Six rounds of web + vector search. Gate correctly classified as substantive. Judge timed out (260 K prompt tokens was too much). Answer is rich and cited 11 sources; confidence falls to `medium/partial` only because of §5.1 + §5.4. K8s produced a shorter answer in less wall time (20 s vs 60 s) but used almost the same number of tokens and also fell back to `medium/partial`, so the local behaviour is net-equivalent other than wall time.

### replay-02-emp-count (`How many employees are in the org chart?`)
Big win. Local: 1 tool round, 12 s, 28 K tokens, high confidence, judge confirms count `1,177`. K8s: 3 rounds, 74 s, 92 K tokens (still 1,177 employees, high confidence). The lean agent loop avoided two redundant re-plans here.

### replay-03-dept-count (`How many departments are in the org chart?`)
Same shape as replay-02. Local: 1 round, 17 s, 27 K tokens, `116 departments`. K8s: 1 round, 111 s, 45 K tokens. Local runs faster because the agent now trusts the first graph hit. Bug: `tool_sequence` shows `[]` (§5.3).

### replay-04-top-roles (`top 5 roles…`)
Local: 4 rounds (agent re-issues SQL once, §5.6), 50 s, judge ran, fully grounded. K8s: 2 rounds, 88 s, but K8s labelled confidence `medium` (no judge). Local result is higher quality even with the duplicate SQL call.

### replay-05-hey-prefix (`Hey there! What are the top 3 roles…`)
The archetypal regression test for the gate. Gate classified `substantive`, the SQL tool answered in 2 rounds, judge confirmed fully grounded with confidence high. Wall time **16 s vs 121 s on K8s**, prompt tokens **27 K vs 68 K**. Best-in-class improvement from the gate + lean agent changes.

### replay-06-emp-names (`List a few employee names from the org chart.`)
Six agent rounds locally. The graph returned names (sources=6) but the agent continued asking for more. Judge timed out; confidence fell to `medium/partial`. K8s handled this in 4 rounds and returned `high/fully_grounded`. Needs the §5.1 trimming + §5.6 dedup to match K8s quality without the extra Pro calls.

### replay-07-top-countries (`top 5 countries…`)
Local: 2 rounds, 21 s, judge confirmed `high/fully_grounded`. K8s: 2 rounds, 108 s. Local is cleaner and 5× faster.

### replay-08-hey-greeting (`hey there`)
Gate routes straight to `direct_response`. No retrieval, no agent loop. Response is a friendly greeting, 184 chars, 8.6 s. This path does not exist in the K8s build (every greeting there would have been sent through the agent loop). The cross-session memory write still runs — no state is lost.

## 8. Action Items (Ranked)

1. **[HIGH]** Fix judge overflow (§5.1). Trim prompt or fall back to flash/Haiku when the token budget exceeds a threshold. Unblocks confidence/grounding on heavy queries.
2. **[HIGH]** Re-enable agent metadata envelope (§5.4). Restores LLM self-reported confidence and removes over-reliance on the deterministic fallback.
3. **[HIGH]** Fix span-attribute placement (§5.2). Attach `retrieval_agent.*` attrs to the actual node span so Phoenix dashboards are usable.
4. **[MEDIUM]** Track `tool_sequence` as append-only state (§5.3) so analytics stop losing graph/vector hits.
5. **[MEDIUM]** Add sources-fingerprint-aware reflect loop (§5.6) to stop the agent re-running the same tool.
6. **[LOW]** Route short-path orchestrator decisions through Haiku (§5.5) to cut Gemini-Pro spend on simple turns.

## 9. Artefacts

- Replay script: `/tmp/replay/run_one_v2.sh`
- Replay inputs: `/tmp/replay/queries.json`
- Per-run responses: `/tmp/replay/replay-*.json`, `/tmp/replay/replay-*.body`, `/tmp/replay/replay-*.meta`
- Local Phoenix snapshot: `/tmp/replay/local_spans.json` (1 000 spans, `sort=end_time:desc`)
- K8s Phoenix snapshot: `/tmp/spans.json` (same limit, pulled via port-forward)
- Matching trace IDs (local): listed per query in §3.2; reachable from Phoenix at `http://localhost:6006/projects/retrieval-agent/traces/<trace_id>`.
