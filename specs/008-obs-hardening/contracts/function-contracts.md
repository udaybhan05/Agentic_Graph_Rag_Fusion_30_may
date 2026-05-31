# Function Contracts: Observability Platform Hardening

---

## `strip_otlp_path(url: str) -> str`

**Module**: `retrieval_agent.observability.url_utils`

**Contract**:
- Given `url` ending in `/v1/traces` → returns `url` with that suffix removed
- Given `url` NOT ending in `/v1/traces` → returns `url` unchanged
- Given `url == ""` → returns `""`
- Pure function; no I/O; no side effects

**Test cases**:
```
"http://phoenix:6006/v1/traces"   → "http://phoenix:6006"
"http://phoenix:6006"             → "http://phoenix:6006"
"http://phoenix:6006/v1/traces/x" → "http://phoenix:6006/v1/traces/x"
""                                → ""
"http://host/api/v1/traces"       → "http://host/api"
```

---

## `extract_contexts(tool_output: str) -> list[str]`

**Module**: `retrieval_agent.evaluation.context_utils`

**Contract**:
- Input: raw tool output string (may be JSON or plain text)
- Output: list of clean prose strings, one per retrieved document
- Empty/unparseable input returns `[]`
- Never raises; exceptions caught internally and return `[]`
- Handles three JSON shapes:
  1. `{"results": [{"content": "..."}, ...]}` — wrapped dict
  2. `[{"content": "...", "score": ...}, ...]` — flat list
  3. `{"content": "{\"results\": [...]}"}` — nested JSON string

---

## `log_evaluation(span_id: str, name: str, score: float, label: str | None, explanation: str | None) -> bool`

**Module**: `retrieval_agent.observability.scoring`

**Contract** (post-rename FR-003):
- `span_id` replaces `trace_id`; semantics unchanged
- Returns `True` on success, `False` on failure (no exception raised)
- Writes annotation to the span identified by `span_id` in Phoenix

**Breaking change**: Callers that pass `trace_id=...` as keyword arg must update to `span_id=...`.

---

## `_get_client(self)` — TraceFetcher

**Module**: `retrieval_agent.evaluation.trace_fetcher`

**Contract** (post FR-019 fix):
- MUST acquire `self._client_lock` before checking `self._client is None`
- Double-checked locking: recheck after acquiring lock
- Phoenix client constructor has no I/O → no deadlock risk
- Thread-safe lazy initialization guaranteed

---

## `_eval_lra(status_code, body, error, expected_tool_path="domain") -> tuple[bool, str]`

**Module**: `scripts.golden_query_suite`

**Contract** (post FR-016 fix):
- `expected_tool_path == "direct"` → empty sources are acceptable; evaluates answer quality only
- `expected_tool_path in {"domain", "sql", "graph"}` → empty sources cause failure
- Answer must be non-empty string regardless of tool path

---

## Gate enforcement — golden_query_suite.main()

**Contract** (post FR-015 fix):
- After all cases run, read `AcceptanceGatesConfig` from `EvalSettings`
- Check 1: `pass_ratio = passed / total` — if `< golden_pass_ratio_min`, exit non-zero with message `"GATE FAILED: pass_ratio {pass_ratio:.1%} < {golden_pass_ratio_min:.1%}"`
- Check 2: compute p95 of LRA latencies — if `> lra_p95_latency_ms_max`, exit non-zero with message `"GATE FAILED: LRA p95 latency {p95}ms > {lra_p95_latency_ms_max}ms"`
- Check 3: `confidence_coverage_min` — N/A for golden suite (no LLM eval in suite); skip
- On pass: exit zero
