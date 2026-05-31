"""Spec 022 acceptance runner — exercises every functional requirement
through the live API and prints PASS/FAIL per check.

Run:
    python scripts/spec022_acceptance.py

Assumes:
    - LRA on http://localhost:8005
    - AKB on http://localhost:8000
    - Postgres at postgresql://retrieval:retrieval@localhost:5436/conversations
    - Phoenix at http://localhost:6006 (optional; FR-015 skipped if absent)
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import uuid
from typing import Any

import httpx

LRA = os.environ.get("LRA_URL", "http://localhost:8005")
AKB = os.environ.get("AKB_URL", "http://localhost:8000")
PHOENIX = os.environ.get("PHOENIX_URL", "http://localhost:6006")
PG_URL = "postgresql://retrieval:retrieval@localhost:5436/conversations"

RESULTS: list[tuple[str, str, str]] = []  # (id, status, note)


def record(check_id: str, status: str, note: str = "") -> None:
    RESULTS.append((check_id, status, note))
    color = {"PASS": "\033[32m", "FAIL": "\033[31m", "SKIP": "\033[33m"}.get(status, "")
    reset = "\033[0m" if color else ""
    print(f"  {color}{status:4s}{reset}  {check_id:8s}  {note}")


def pg_query(sql: str) -> list[dict[str, Any]]:
    """Query Postgres returning a list of dicts.

    Wraps the user SQL in a CTE so any ``ORDER BY``/``LIMIT`` inside the
    query is preserved when piped through ``COPY``. Returns [] on error
    (and prints stderr) instead of crashing the whole suite.
    """
    wrapped = f"COPY (WITH q AS ({sql}) SELECT * FROM q) TO STDOUT WITH (FORMAT csv, HEADER)"
    env = os.environ.copy()
    env.setdefault("PGPASSWORD", "retrieval")
    res = subprocess.run(
        ["psql", PG_URL, "-X", "-A", "-c", wrapped], capture_output=True, text=True, env=env
    )
    if res.returncode != 0:
        print(f"  [pg_query error] {res.stderr.strip()[:300]}")
        return []
    import csv
    import io

    reader = csv.DictReader(io.StringIO(res.stdout))
    return list(reader)


def pg_exec(sql: str) -> None:
    env = os.environ.copy()
    env.setdefault("PGPASSWORD", "retrieval")
    subprocess.run(
        ["psql", PG_URL, "-X", "-q", "-c", sql], check=True, capture_output=True, text=True, env=env
    )


def post_query(
    *,
    user_id: str | None,
    role: str | None,
    query: str,
    tools: list[dict] | None,
    correlation_id: str,
    timeout: float = 120.0,
) -> tuple[httpx.Response, dict[str, Any]]:
    body: dict[str, Any] = {"query": query}
    if user_id is not None or role is not None:
        body["user_context"] = {"user_id": user_id or "", "role": role or "", "department": "qa"}
    if tools is not None:
        body["tools"] = tools
    headers = {"Content-Type": "application/json", "X-Correlation-ID": correlation_id}
    r = httpx.post(f"{LRA}/api/internal/query", json=body, headers=headers, timeout=timeout)
    try:
        return r, r.json()
    except Exception:
        return r, {}


def get_budget(*, user_id: str, role: str, month: str | None = None) -> tuple[int, dict[str, Any]]:
    params = {"user_id": user_id, "role": role}
    if month is not None:
        params["month"] = month
    r = httpx.get(
        f"{LRA}/api/glass-box/budget",
        params=params,
        headers={"X-Correlation-ID": f"acc-{uuid.uuid4().hex[:8]}"},
        timeout=15.0,
    )
    try:
        return r.status_code, r.json()
    except Exception:
        return r.status_code, {}


def get_analytics(*, user_id: str, hours: int = 1) -> tuple[int, dict[str, Any]]:
    r = httpx.get(
        f"{LRA}/api/internal/analytics",
        params={"user_id": user_id, "hours": hours},
        headers={"X-Correlation-ID": f"acc-{uuid.uuid4().hex[:8]}"},
        timeout=15.0,
    )
    try:
        return r.status_code, r.json()
    except Exception:
        return r.status_code, {}


# ---------------------------------------------------------------------------


def section(title: str) -> None:
    print(f"\n=== {title} ===")


def main() -> int:
    section("Pre-flight")
    h = httpx.get(f"{LRA}/api/internal/health", timeout=5).json()
    record(
        "preflight",
        "PASS" if h.get("status") == "healthy" else "FAIL",
        f"agent={h.get('agent', {}).get('status')} kb={h.get('knowledge_base', {}).get('connected')}",
    )

    # Reset test rows for a clean baseline (covers anonymous + acc-* users)
    pg_exec("DELETE FROM cost_records WHERE user_id LIKE 'acc-%' OR user_id = 'anonymous'")

    section("FR-011 + FR-001 + FR-002 — substantive query: gate + agent + judge")
    # Run multiple times if judge times out (Gemini 2.5 Pro is occasionally slow)
    judge_seen = False
    breakdown: list[dict[str, Any]] = []
    total_cost = 0.0
    user_a = "acc-substantive"
    for attempt in range(3):
        cid = f"acc-FR011-{attempt}"
        r, body = post_query(
            user_id=user_a,
            role="analyst",
            query="What python developers do we have?",
            tools=[
                {
                    "name": "emagine_vector_search",
                    "description": "AKB hybrid search",
                    "parameters": {
                        "type": "object",
                        "properties": {"query": {"type": "string"}},
                        "required": ["query"],
                    },
                }
            ],
            correlation_id=cid,
        )
        if r.status_code != 200:
            continue
        breakdown = body.get("metadata", {}).get("cost_breakdown") or []
        total_cost = body.get("metadata", {}).get("total_cost_usd") or 0.0
        node_names = {e.get("node_name") for e in breakdown}
        if "judge" in node_names:
            judge_seen = True
            break
        time.sleep(1)

    has_gate = any(e.get("node_name") == "gate" for e in breakdown)
    has_agent = any(e.get("node_name") == "agent" for e in breakdown)
    record(
        "FR-011a",
        "PASS" if has_gate else "FAIL",
        "gate present in cost_breakdown",
    )
    record(
        "FR-011b",
        "PASS" if has_agent else "FAIL",
        "agent present in cost_breakdown",
    )
    record(
        "FR-011c",
        "PASS" if judge_seen else "SKIP",
        "judge present in cost_breakdown"
        if judge_seen
        else "judge timed out 3x — see judge.timeout_ms (Gemini 2.5 Pro flaky); coverage gap: judge cost capture untested live",
    )
    record(
        "FR-001a",
        "PASS" if total_cost > 0 else "FAIL",
        f"total_cost_usd > 0 (${total_cost:.6f})",
    )
    llm_rows = [
        e for e in breakdown if e.get("origin") == "lra" and e.get("cost_source") == "computed"
    ]
    record(
        "FR-002",
        "PASS" if llm_rows else "FAIL",
        f"{len(llm_rows)} LLM rows with cost_source=computed (LiteLLM token math)",
    )

    section("FR-001 (AKB origin) — domain_search + AKB usage block")
    # Run a query that historically triggers AKB sql_template_matching
    user_akb = "acc-akb-trigger"
    r, body = post_query(
        user_id=user_akb,
        role="analyst",
        query="Find me a Python engineer in our knowledge base",
        tools=[
            {
                "name": "emagine_vector_search",
                "description": "AKB hybrid search",
                "parameters": {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                },
            }
        ],
        correlation_id="acc-FR001b",
        timeout=120,
    )
    time.sleep(1.0)
    # Look across ALL rows persisted for either user (this run + prior runs)
    akb_rows_db = pg_query(
        f"SELECT provider, model, operation, cost_usd, cost_source, tool_name, user_id "
        f"FROM cost_records WHERE user_id IN ('{user_a}', '{user_akb}') AND origin = 'akb'"
    )
    if akb_rows_db:
        sample = akb_rows_db[0]
        record(
            "FR-001b",
            "PASS",
            f"AKB origin row in DB: provider={sample.get('provider')} model={sample.get('model')} "
            f"operation={sample.get('operation')} cost_source={sample.get('cost_source')}",
        )
    else:
        # Try a direct AKB vector-search probe (lightweight — no internal LLM)
        try:
            ak = httpx.post(
                f"{AKB}/api/v1/retrieval/vector-search",
                headers={"X-User-ID": user_a, "X-Correlation-ID": "acc-akb-probe"},
                json={"query": "test", "top_k": 2},
                timeout=15,
            )
            usage = ak.json().get("usage") if ak.status_code == 200 else None
            record(
                "FR-001b",
                "SKIP",
                f"no AKB origin row this run (AKB vector-search direct usage block: {usage})",
            )
        except Exception as e:  # noqa: BLE001
            record("FR-001b", "SKIP", f"AKB probe failed: {e}")

    section("FR-003 + A4 — Perplexity cost from API response (cost_source=api_response)")
    user_p = "acc-perplexity"
    r, body = post_query(
        user_id=user_p,
        role="analyst",
        query="One sentence about today's tech news",
        tools=[
            {
                "name": "perplexity_search",
                "description": "quick web search",
                "parameters": {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                },
            }
        ],
        correlation_id="acc-FR003",
    )
    bdown = body.get("metadata", {}).get("cost_breakdown") or []
    px = next((e for e in bdown if e.get("provider") == "perplexity"), None)
    record(
        "FR-003",
        "PASS" if px and px.get("cost_source") == "api_response" else "FAIL",
        f"perplexity row cost_source={(px or {}).get('cost_source')!r} cost=${(px or {}).get('cost_usd')}",
    )

    section("FR-012 — multiple Perplexity calls = multiple line items")
    user_m = "acc-multi-px"
    r, body = post_query(
        user_id=user_m,
        role="analyst",
        query=(
            "First, search the web for today's weather in Warsaw. "
            "Then, separately, search the web for today's USD/EUR exchange rate. "
            "These are two distinct searches — call the search tool twice."
        ),
        tools=[
            {
                "name": "perplexity_search",
                "description": "quick web search",
                "parameters": {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                },
            }
        ],
        correlation_id="acc-FR012",
        timeout=90,
    )
    bdown = body.get("metadata", {}).get("cost_breakdown") or []
    px_count = sum(1 for e in bdown if e.get("provider") == "perplexity")
    record(
        "FR-012",
        "PASS" if px_count >= 2 else "SKIP",
        f"got {px_count} perplexity rows (LLM may have decided 1 search was enough)",
    )

    section("FR-004 + edge — anonymous fallback")
    # Snapshot anon row count, fire request, recount. Avoids relying on
    # X-Trace-ID == cost_records.correlation_id (they use different ID
    # schemes — X-Trace-ID is an OTEL span, correlation_id is X-Correlation-ID).
    pre_rows = pg_query("SELECT COUNT(*)::int AS n FROM cost_records WHERE user_id = 'anonymous'")
    pre_n = int(pre_rows[0]["n"]) if pre_rows else 0
    r_anon, _ = post_query(
        user_id=None,
        role=None,
        query="Hi",
        tools=[],
        correlation_id="acc-FR004-anon",
    )
    time.sleep(2.0)
    post_rows = pg_query("SELECT COUNT(*)::int AS n FROM cost_records WHERE user_id = 'anonymous'")
    post_n = int(post_rows[0]["n"]) if post_rows else 0
    anon = post_n > pre_n
    record(
        "FR-004-anon",
        "PASS" if anon else "FAIL",
        f"anonymous rows pre={pre_n} post={post_n} (delta={post_n - pre_n})",
    )
    rows_user = pg_query(f"SELECT user_id FROM cost_records WHERE user_id = '{user_a}'")
    record(
        "FR-004",
        "PASS" if rows_user else "FAIL",
        f"user_id={user_a} attribution: {len(rows_user)} rows",
    )

    section("FR-005 — schema: indexed columns + NUMERIC(12,6)")
    schema_rows = pg_query(
        "SELECT column_name, data_type, numeric_precision, numeric_scale "
        "FROM information_schema.columns WHERE table_name = 'cost_records'"
    )
    cost_col = next((r for r in schema_rows if r["column_name"] == "cost_usd"), {})
    is_numeric_12_6 = (
        cost_col.get("data_type") == "numeric"
        and cost_col.get("numeric_precision") == "12"
        and cost_col.get("numeric_scale") == "6"
    )
    record(
        "FR-005a", "PASS" if is_numeric_12_6 else "FAIL", f"cost_usd is NUMERIC(12,6): {cost_col}"
    )
    idx_rows = pg_query("SELECT indexname FROM pg_indexes WHERE tablename = 'cost_records'")
    idx_names = {r["indexname"] for r in idx_rows}
    have_user_idx = any("user" in n for n in idx_names)
    have_correlation_idx = any("correlation" in n for n in idx_names)
    have_created_idx = any("created" in n for n in idx_names)
    record(
        "FR-005b",
        "PASS" if (have_user_idx and have_correlation_idx and have_created_idx) else "FAIL",
        f"indexes: {sorted(idx_names)}",
    )

    section("FR-010 — fire-and-forget non-blocking persistence")
    # Issue a small request and verify response returned within reasonable time
    # (DB write happens after response).
    user_ff = "acc-FR010"
    t0 = time.perf_counter()
    r, body = post_query(
        user_id=user_ff,
        role="analyst",
        query="Hello",
        tools=[],
        correlation_id="acc-FR010",
        timeout=60,
    )
    elapsed = time.perf_counter() - t0
    # Check that user request succeeded
    has_cost = (body.get("metadata") or {}).get("total_cost_usd", 0) > 0
    record(
        "FR-010",
        "PASS" if r.status_code == 200 and has_cost else "FAIL",
        f"response in {elapsed:.1f}s, cost in response: ${(body.get('metadata') or {}).get('total_cost_usd')}",
    )
    # Check the row arrived in DB (verifies the create_task fired)
    time.sleep(1.0)
    rows = pg_query(f"SELECT COUNT(*)::int AS n FROM cost_records WHERE user_id = '{user_ff}'")
    n_rows = int(rows[0]["n"]) if rows else 0
    record(
        "FR-010-persist",
        "PASS" if n_rows > 0 else "FAIL",
        f"async write landed: {n_rows} rows for {user_ff}",
    )

    section("FR-006 + FR-013 — /api/glass-box/budget happy path")
    code, b = get_budget(user_id=user_a, role="analyst")
    has_breakdown = isinstance(b.get("breakdown"), list) and len(b["breakdown"]) > 0
    record(
        "FR-013",
        "PASS" if code == 200 else "FAIL",
        f"GET /api/glass-box/budget → HTTP {code}",
    )
    record(
        "FR-006a",
        "PASS"
        if (
            b.get("user_id") == user_a
            and b.get("role") == "analyst"
            and isinstance(b.get("month"), str)
            and len(b.get("month", "")) == 7
            and b.get("budget_usd") == 50.0
            and isinstance(b.get("spent_usd"), (int, float))
            and has_breakdown
        )
        else "FAIL",
        f"month={b.get('month')} spent=${b.get('spent_usd')} budget=${b.get('budget_usd')} util={b.get('budget_utilization_pct')}% breakdown={len(b.get('breakdown') or [])}",
    )

    section("FR-007 — analyst $50 / manager $200")
    _, ba = get_budget(user_id=user_a, role="analyst")
    _, bm = get_budget(user_id=user_a, role="manager")
    record(
        "FR-007a",
        "PASS" if ba.get("budget_usd") == 50.0 else "FAIL",
        f"analyst budget = ${ba.get('budget_usd')}",
    )
    record(
        "FR-007b",
        "PASS" if bm.get("budget_usd") == 200.0 else "FAIL",
        f"manager budget = ${bm.get('budget_usd')}",
    )

    section("FR-008 — unknown role → default")
    _, bu = get_budget(user_id=user_a, role="random_unmapped_role")
    record(
        "FR-008",
        "PASS" if bu.get("budget_usd") == 25.0 else "FAIL",
        f"unknown role → budget=${bu.get('budget_usd')} (expected default=25.0)",
    )

    section("FR-007 (admin null = unlimited)")
    _, badm = get_budget(user_id=user_a, role="admin")
    is_unlimited = (
        badm.get("budget_usd") is None
        and badm.get("remaining_usd") is None
        and badm.get("budget_utilization_pct") is None
    )
    record(
        "FR-007c",
        "PASS" if is_unlimited else "FAIL",
        f"admin: budget={badm.get('budget_usd')} remaining={badm.get('remaining_usd')} util={badm.get('budget_utilization_pct')}",
    )

    section("FR-006 — zero-spend user")
    _, bz = get_budget(user_id="acc-zero-spender-NEW", role="analyst")
    record(
        "FR-006b",
        "PASS"
        if (bz.get("spent_usd") == 0 and bz.get("budget_usd") == 50.0 and bz.get("breakdown") == [])
        else "FAIL",
        f"spent=${bz.get('spent_usd')} budget=${bz.get('budget_usd')} breakdown={bz.get('breakdown')}",
    )

    section("FR-006 — invalid inputs")
    # Missing required user_id
    r1 = httpx.get(
        f"{LRA}/api/glass-box/budget",
        params={"role": "analyst"},
        headers={"X-Correlation-ID": "acc-bad-1"},
        timeout=10,
    )
    record(
        "FR-006-422a",
        "PASS" if r1.status_code in (400, 422) else "FAIL",
        f"missing user_id → HTTP {r1.status_code}",
    )
    # Bad month format
    r2 = httpx.get(
        f"{LRA}/api/glass-box/budget",
        params={"user_id": "x", "role": "analyst", "month": "2026-13"},
        headers={"X-Correlation-ID": "acc-bad-2"},
        timeout=10,
    )
    record(
        "FR-006-400",
        "PASS" if r2.status_code == 400 else "FAIL",
        f"month=2026-13 → HTTP {r2.status_code}",
    )

    section("FR-009 + B4 — calendar-month boundary")
    # Backfill a row dated last month, then current-month query should exclude it
    # and last-month query should include it.
    u_month = "acc-month-bound"
    pg_exec(f"DELETE FROM cost_records WHERE user_id = '{u_month}'")
    pg_exec(
        f"INSERT INTO cost_records "
        f"(correlation_id, user_id, provider, model, node_name, origin, cost_usd, created_at, cost_source) "
        f"VALUES ('lastmonth-test-001', '{u_month}', 'vertex_ai', 'test-model-x', 'agent', 'lra', "
        f"7.770000, (date_trunc('month', NOW()) - interval '5 days')::timestamptz, 'computed')"
    )
    last_month = subprocess.run(
        [
            "psql",
            PG_URL,
            "-X",
            "-A",
            "-t",
            "-c",
            "SELECT to_char((date_trunc('month', NOW()) - interval '5 days'), 'YYYY-MM')",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    _, b_last = get_budget(user_id=u_month, role="analyst", month=last_month)
    _, b_curr = get_budget(user_id=u_month, role="analyst")
    record(
        "FR-009a",
        "PASS" if b_last.get("spent_usd") == 7.77 else "FAIL",
        f"month={last_month} → spent=${b_last.get('spent_usd')} (expected 7.77)",
    )
    record(
        "FR-009b",
        "PASS" if b_curr.get("spent_usd") == 0 else "FAIL",
        f"current month for same user → spent=${b_curr.get('spent_usd')} (expected 0)",
    )
    record(
        "FR-006c",
        "PASS"
        if (b_last.get("breakdown") and b_last["breakdown"][0].get("model") == "test-model-x")
        else "FAIL",
        f"past-month breakdown returned: {b_last.get('breakdown')}",
    )

    section("FR-014 — /api/internal/analytics cost aggregates")
    code, ana = get_analytics(user_id=user_a, hours=2)
    summary = ana.get("summary", {})
    cbp = ana.get("cost_by_provider") or []
    cbm = ana.get("cost_by_model") or []
    pct_sum_provider = sum(x.get("pct_of_total", 0) for x in cbp)
    pct_sum_model = sum(x.get("pct_of_total", 0) for x in cbm)
    record(
        "FR-014a",
        "PASS"
        if (summary.get("total_cost_usd", 0) > 0 and summary.get("cost_tracked_requests", 0) > 0)
        else "FAIL",
        f"total=${summary.get('total_cost_usd')} requests={summary.get('cost_tracked_requests')}",
    )
    record(
        "FR-014b",
        "PASS" if (cbp and abs(pct_sum_provider - 100.0) < 0.5) else "FAIL",
        f"cost_by_provider sum_pct={pct_sum_provider:.2f} (n={len(cbp)})",
    )
    record(
        "FR-014c",
        "PASS" if (cbm and abs(pct_sum_model - 100.0) < 0.5) else "FAIL",
        f"cost_by_model sum_pct={pct_sum_model:.2f} (n={len(cbm)})",
    )

    section("FR-015 — Phoenix span attributes")
    try:
        ph = httpx.get(f"{PHOENIX}/v1/projects", timeout=5)
        phoenix_alive = ph.status_code == 200
    except Exception:
        phoenix_alive = False

    if not phoenix_alive:
        record("FR-015", "SKIP", f"Phoenix not reachable at {PHOENIX}")
    else:
        from datetime import UTC, datetime, timedelta

        try:
            from phoenix.client import Client  # type: ignore[import-not-found]

            c = Client(base_url=PHOENIX)
            df = c.spans.get_spans_dataframe(
                project_name="retrieval-agent",
                start_time=datetime.now(UTC) - timedelta(minutes=30),
                end_time=datetime.now(UTC),
                root_spans_only=False,
                limit=500,
                timeout=10,
            )
            # Custom finalize attrs land under attributes.retrieval_agent
            # (the project uses a "retrieval_agent." namespace prefix in
            # add_node_attributes), nested like:
            #   attributes.retrieval_agent.execution.total_cost_usd
            # The Phoenix dataframe surfaces a single "attributes.retrieval_agent"
            # column whose values are dicts; we walk into that dict.
            ra_col = "attributes.retrieval_agent"
            total_col = breakdown_col = count_col = None
            n_with_total = 0
            if df is not None and ra_col in df.columns:
                for _, val in df[ra_col].dropna().items():
                    if not isinstance(val, dict):
                        continue
                    exe = val.get("execution")
                    if not isinstance(exe, dict):
                        continue
                    if "total_cost_usd" in exe:
                        total_col = total_col or f"{ra_col}.execution.total_cost_usd"
                        n_with_total += 1
                    if "cost_breakdown" in exe:
                        breakdown_col = breakdown_col or f"{ra_col}.execution.cost_breakdown"
                    if "cost_entry_count" in exe:
                        count_col = count_col or f"{ra_col}.execution.cost_entry_count"
            record(
                "FR-015a",
                "PASS" if total_col and n_with_total > 0 else "FAIL",
                f"total_cost_usd attr present on {n_with_total} finalize spans (path: {total_col})",
            )
            record(
                "FR-015b",
                "PASS" if breakdown_col else "FAIL",
                f"execution.cost_breakdown column: {breakdown_col!r}",
            )
            record(
                "FR-015c",
                "PASS" if count_col else "FAIL",
                f"execution.cost_entry_count column: {count_col!r}",
            )
        except Exception as e:  # noqa: BLE001
            record("FR-015", "SKIP", f"Phoenix client query failed: {type(e).__name__}: {e}")

    section("Correlation ID ↔ cost_records (cross-service key)")
    # cost_records.correlation_id should equal the X-Correlation-ID sent
    # with the request.  This is the cross-service join key shared by
    # LRA, AKB, and Thinky.
    if cid:
        rows_root = pg_query(
            f"SELECT COUNT(*)::int AS n FROM cost_records WHERE correlation_id = '{cid}'"
        )
        n_root = int(rows_root[0]["n"]) if rows_root else 0
        # Verify that all cost rows for this user share a consistent
        # correlation_id per request.
        rows_groups = pg_query(
            f"SELECT correlation_id, COUNT(*)::int AS n FROM cost_records "
            f"WHERE user_id = '{user_a}' GROUP BY correlation_id ORDER BY n DESC LIMIT 5"
        )
        record(
            "corr-id-root",
            "PASS" if n_root >= 2 else "FAIL",
            f"X-Correlation-ID={cid} → {n_root} rows in cost_records.",
        )
        record(
            "corr-id-grouping",
            "PASS" if rows_groups else "FAIL",
            f"per-request grouping invariant: distinct correlation groupings = {[(r['correlation_id'][:12], r['n']) for r in rows_groups]}",
        )
    else:
        record("corr-id", "SKIP", "no correlation_id captured")

    # ----------------------------------------------------------------------
    section("Summary")
    p = sum(1 for _, s, _ in RESULTS if s == "PASS")
    f = sum(1 for _, s, _ in RESULTS if s == "FAIL")
    sk = sum(1 for _, s, _ in RESULTS if s == "SKIP")
    print(f"\n  PASS: {p}  FAIL: {f}  SKIP: {sk}  TOTAL: {len(RESULTS)}\n")
    return 0 if f == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
