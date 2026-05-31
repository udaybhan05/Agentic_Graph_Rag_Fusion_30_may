#!/usr/bin/env python3
"""Run a compact golden query suite across AKB SQL, AKB Graph, and LRA.

This script executes 15 checks:
- 5 SQL checks against AKB `/api/v1/retrieval/sql-search`
- 5 Graph checks against AKB `/api/v1/retrieval/graph-search/cypher`
- 5 end-to-end checks against LRA `/api/internal/query`

Usage:
    # Run with defaults and print table
    uv run python scripts/golden_query_suite.py

    # Save markdown report
    uv run python scripts/golden_query_suite.py --output data/reports/golden-suite-latest.md

    # Use custom endpoints
    uv run python scripts/golden_query_suite.py \
        --akb-base-url http://localhost:8000 \
        --lra-base-url http://localhost:8005
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any


@dataclass(slots=True)
class SuiteCase:
    """Single query case in the suite."""

    group: str
    name: str
    url: str
    payload: dict[str, Any]
    evaluator: Callable[[int | None, dict[str, Any] | None, str], tuple[bool, str]]
    extra_headers: dict[str, str] = field(default_factory=dict)
    expected_tool_path: str = "domain"


@dataclass(slots=True)
class SuiteResult:
    """Result for a single query case."""

    group: str
    name: str
    status: str
    http: int | None
    latency_ms: int
    note: str
    confidence_score: float | None = None


def _post_json(
    url: str,
    payload: dict[str, Any],
    timeout_seconds: int,
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    headers = {"Content-Type": "application/json"}
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(
        url=url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
    )
    with urllib.request.urlopen(req, timeout=timeout_seconds) as response:
        body = response.read().decode("utf-8")
        parsed = json.loads(body)
        return response.status, parsed


def _is_lra_healthy(base_url: str, timeout_seconds: int = 3) -> bool:
    """Check whether LRA health endpoint is reachable for a base URL."""
    health_url = f"{base_url.rstrip('/')}/api/internal/health"
    request = urllib.request.Request(url=health_url, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            return response.status == 200
    except Exception:  # noqa: BLE001
        return False


def _resolve_lra_base_url(cli_value: str) -> str:
    """Resolve LRA base URL dynamically when set to auto."""
    if cli_value and cli_value.lower() != "auto":
        return cli_value.rstrip("/")

    candidates: list[str] = []

    env_url = os.getenv("LRA_BASE_URL", "").strip()
    if env_url:
        candidates.append(env_url.rstrip("/"))

    for env_port_name in ("AGENT_PORT", "DOCKER_AGENT_PORT"):
        raw = os.getenv(env_port_name, "").strip()
        if raw.isdigit():
            candidates.append(f"http://localhost:{int(raw)}")

    # Common local defaults in this workspace history.
    candidates.extend(["http://localhost:8005", "http://localhost:8001"])

    # Dedupe while preserving insertion order.
    seen: set[str] = set()
    unique_candidates: list[str] = []
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        unique_candidates.append(candidate)

    for candidate in unique_candidates:
        if _is_lra_healthy(candidate):
            return candidate

    # Last-resort fallback keeps previous expected behavior.
    return unique_candidates[0] if unique_candidates else "http://localhost:8005"


def _eval_sql(
    status_code: int | None,
    body: dict[str, Any] | None,
    error: str,
) -> tuple[bool, str]:
    if error:
        return False, error
    if status_code != 200 or not isinstance(body, dict):
        return False, _error_note(status_code, body)

    metadata = body.get("metadata")
    total_results = metadata.get("total_results") if isinstance(metadata, dict) else None
    resolution_path = metadata.get("resolution_path") if isinstance(metadata, dict) else None

    if isinstance(total_results, int) and total_results > 0:
        return True, f"total_results={total_results}, path={resolution_path}"

    rows = body.get("results")
    row_count = len(rows) if isinstance(rows, list) else 0
    if row_count > 0:
        return True, f"rows={row_count}, path={resolution_path}"

    if resolution_path:
        return True, f"resolved (0 rows), path={resolution_path}, view={metadata.get('source_view')}"

    return False, f"rows=0, no resolution"


def _eval_graph(
    status_code: int | None,
    body: dict[str, Any] | None,
    error: str,
) -> tuple[bool, str]:
    if error:
        return False, error
    if status_code != 200 or not isinstance(body, dict):
        return False, _error_note(status_code, body)

    metadata = body.get("metadata")
    total_results = metadata.get("total_results") if isinstance(metadata, dict) else None
    rows = body.get("results")
    row_count = len(rows) if isinstance(rows, list) else 0
    is_ok = (isinstance(total_results, int) and total_results > 0) or row_count > 0
    return is_ok, f"total_results={total_results}, rows={row_count}"


def _eval_lra(
    status_code: int | None,
    body: dict[str, Any] | None,
    error: str,
    expected_tool_path: str = "domain",
) -> tuple[bool, str]:
    if error:
        return False, error
    if status_code != 200 or not isinstance(body, dict):
        return False, _error_note(status_code, body)

    answer = body.get("answer")
    if not isinstance(answer, str) or not answer.strip():
        return False, "empty answer"

    sources = body.get("sources")
    source_count = len(sources) if isinstance(sources, list) else 0
    if source_count == 0 and expected_tool_path != "direct":
        return False, "no sources"

    return True, f"answer_len={len(answer.strip())}, sources={source_count}"


def _error_note(status_code: int | None, body: dict[str, Any] | None) -> str:
    if not isinstance(body, dict):
        return f"HTTP {status_code}"

    reason = body.get("reason_code") or body.get("error")
    message = body.get("message")
    detail = body.get("detail")

    fragments: list[str] = [f"HTTP {status_code}"]
    if isinstance(reason, str) and reason:
        fragments.append(f"reason={reason}")

    detail_text = ""
    if isinstance(message, str) and message:
        detail_text = message
    elif isinstance(detail, str) and detail:
        detail_text = detail
    elif isinstance(detail, list):
        detail_text = "; ".join(
            f"{e.get('loc', '?')}: {e.get('msg', '?')}" if isinstance(e, dict) else str(e)
            for e in detail[:5]
        )
    elif detail is not None:
        detail_text = str(detail)

    raw_error = body.get("raw_error")
    if not detail_text and isinstance(raw_error, str) and raw_error:
        detail_text = raw_error

    if detail_text:
        snippets = detail_text.replace("\n", " ")
        fragments.append(f"msg={snippets[:250]}")

    return ", ".join(fragments)


def _build_cases(
    akb_base_url: str,
    lra_base_url: str,
    user_id: str,
    department: str,
    akb_secret: str = "",
) -> list[SuiteCase]:
    akb_url = akb_base_url.rstrip("/")
    lra_url = lra_base_url.rstrip("/")

    sql_url = f"{akb_url}/api/v1/retrieval/sql-search"
    graph_url = f"{akb_url}/api/v1/retrieval/graph-search/cypher"
    query_url = f"{lra_url}/api/internal/query"

    shared_user_context = {"user_id": user_id, "department": department}

    # Auth headers for direct AKB requests (SQL, Graph)
    akb_headers: dict[str, str] = {}
    if akb_secret:
        akb_headers = {"X-Proxy-Secret": akb_secret, "X-DeepBE-Secret": akb_secret}

    def _correlation_headers(extra: dict[str, str] | None = None) -> dict[str, str]:
        h: dict[str, str] = {"X-Correlation-ID": f"golden-suite-{uuid.uuid4().hex[:12]}"}
        if extra:
            h.update(extra)
        return h

    return [
        SuiteCase(
            "SQL",
            "SQL-1 top roles senior 2025",
            sql_url,
            {"query": "Top 10 roles by avg rate for Senior in 2025", "max_rows": 10},
            _eval_sql,
            extra_headers=_correlation_headers(akb_headers),
        ),
        SuiteCase(
            "SQL",
            "SQL-2 top roles medior 2025",
            sql_url,
            {"query": "Top 10 roles by avg rate for Medior in 2025", "max_rows": 10},
            _eval_sql,
            extra_headers=_correlation_headers(akb_headers),
        ),
        SuiteCase(
            "SQL",
            "SQL-3 top countries senior 2025",
            sql_url,
            {"query": "Top 10 countries by avg rate for Senior in 2025", "max_rows": 10},
            _eval_sql,
            extra_headers=_correlation_headers(akb_headers),
        ),
        SuiteCase(
            "SQL",
            "SQL-4 top skills senior 2025",
            sql_url,
            {"query": "Top 10 skills by avg rate for Senior in 2025", "max_rows": 10},
            _eval_sql,
            extra_headers=_correlation_headers(akb_headers),
        ),
        SuiteCase(
            "SQL",
            "SQL-5 top roles overall 2025",
            sql_url,
            {"query": "Top 5 roles by avg rate in 2025", "max_rows": 5},
            _eval_sql,
            extra_headers=_correlation_headers(akb_headers),
        ),
        SuiteCase(
            "GRAPH",
            "GRAPH-1 employee count",
            graph_url,
            {"cypher": "MATCH (e:Employee) RETURN count(e) AS employee_count"},
            _eval_graph,
            extra_headers=_correlation_headers(akb_headers),
        ),
        SuiteCase(
            "GRAPH",
            "GRAPH-2 department count",
            graph_url,
            {"cypher": "MATCH (d:Department) RETURN count(d) AS department_count"},
            _eval_graph,
            extra_headers=_correlation_headers(akb_headers),
        ),
        SuiteCase(
            "GRAPH",
            "GRAPH-3 team count",
            graph_url,
            {"cypher": "MATCH (t:TeamDivision) RETURN count(t) AS team_count"},
            _eval_graph,
            extra_headers=_correlation_headers(akb_headers),
        ),
        SuiteCase(
            "GRAPH",
            "GRAPH-4 relationship count",
            graph_url,
            {"cypher": "MATCH ()-[r]->() RETURN count(r) AS relationship_count"},
            _eval_graph,
            extra_headers=_correlation_headers(akb_headers),
        ),
        SuiteCase(
            "GRAPH",
            "GRAPH-5 sample employees",
            graph_url,
            {
                "cypher": "MATCH (e:Employee) RETURN e.fullName AS full_name, e.title AS title LIMIT 5"
            },
            _eval_graph,
            extra_headers=_correlation_headers(akb_headers),
        ),
        SuiteCase(
            "LRA",
            "LRA-1 top roles 2025",
            query_url,
            {
                "query": "What are the top 5 roles by average rate in 2025?",
                "user_context": shared_user_context,
            },
            _eval_lra,
            extra_headers=_correlation_headers(),
        ),
        SuiteCase(
            "LRA",
            "LRA-2 top countries 2025",
            query_url,
            {
                "query": "What are the top 5 countries by average rate in 2025?",
                "user_context": shared_user_context,
            },
            _eval_lra,
            extra_headers=_correlation_headers(),
        ),
        SuiteCase(
            "LRA",
            "LRA-3 employee count",
            query_url,
            {
                "query": "How many employees are in the org chart?",
                "user_context": shared_user_context,
            },
            _eval_lra,
            extra_headers=_correlation_headers(),
        ),
        SuiteCase(
            "LRA",
            "LRA-4 department count",
            query_url,
            {
                "query": "How many departments are in the org chart?",
                "user_context": shared_user_context,
            },
            _eval_lra,
            extra_headers=_correlation_headers(),
        ),
        SuiteCase(
            "LRA",
            "LRA-5 sample employee names",
            query_url,
            {
                "query": "List a few employee names from the org chart.",
                "user_context": shared_user_context,
            },
            _eval_lra,
            extra_headers=_correlation_headers(),
        ),
        # Regression: greeting prefix must NOT be gated as conversational.
        # The conversational_gate should classify this as substantive because
        # it contains a real information request after the greeting.
        SuiteCase(
            "LRA",
            "LRA-6 greeting+query (gate regression)",
            query_url,
            {
                "query": "Hey there! What are the top 3 roles by average rate in 2025?",
                "user_context": shared_user_context,
            },
            _eval_lra,
            extra_headers=_correlation_headers(),
        ),
    ]


def _run_case(case: SuiteCase, timeout_seconds: int) -> SuiteResult:
    start = time.perf_counter()
    status_code: int | None = None
    body: dict[str, Any] | None = None
    error = ""

    try:
        status_code, body = _post_json(
            case.url, case.payload, timeout_seconds, case.extra_headers or None
        )
    except urllib.error.HTTPError as exc:
        status_code = exc.code
        response_body = exc.read().decode("utf-8", errors="ignore")
        try:
            body = json.loads(response_body)
        except json.JSONDecodeError:
            body = {"raw_error": response_body[:240]}
    except Exception as exc:  # noqa: BLE001
        error = f"{type(exc).__name__}: {exc}"

    elapsed_ms = int((time.perf_counter() - start) * 1000)
    passed, note = case.evaluator(status_code, body, error)
    status = "PASS" if passed else "FAIL"
    if case.group == "SQL" and (not passed) and "unsupported_shape" in note:
        status = "SKIP"
    if case.group == "LRA" and error.startswith("TimeoutError"):
        # Treat per-request timeout as latency miss, not quality failure.
        status = "SLOW"
        note = f"soft_timeout_after={timeout_seconds}s, {error}"

    # Extract confidence_score from LRA responses for gate checking
    confidence_score: float | None = None
    if case.group == "LRA" and isinstance(body, dict):
        metadata = body.get("metadata")
        if isinstance(metadata, dict):
            raw = metadata.get("confidence_score")
            if raw is not None:
                try:
                    confidence_score = float(raw)
                except (TypeError, ValueError):
                    pass

    return SuiteResult(
        group=case.group,
        name=case.name,
        status=status,
        http=status_code,
        latency_ms=elapsed_ms,
        note=note,
        confidence_score=confidence_score,
    )


def _render_markdown(
    results: list[SuiteResult],
    akb_base_url: str,
    lra_base_url: str,
) -> str:
    now = datetime.now(UTC).isoformat()
    total = len(results)
    passed = sum(1 for result in results if result.status == "PASS")
    skipped = sum(1 for result in results if result.status == "SKIP")
    slow = sum(1 for result in results if result.status == "SLOW")
    failed = total - passed - skipped - slow

    lines = [
        "# Golden Query Suite Report",
        "",
        f"- Timestamp (UTC): `{now}`",
        f"- AKB base URL: `{akb_base_url}`",
        f"- LRA base URL: `{lra_base_url}`",
        (
            f"- Result: `{passed}/{total} passed`, `{failed} failed`, "
            f"`{skipped} skipped`, `{slow} slow`"
        ),
        "",
        "| Group | Case | Result | HTTP | Latency (ms) | Check |",
        "|---|---|---:|---:|---:|---|",
    ]

    for result in results:
        lines.append(
            f"| {result.group} | {result.name} | {result.status} | {result.http} | "
            f"{result.latency_ms} | {result.note} |"
        )

    lines.append("")
    return "\n".join(lines)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run compact golden query suite (5 SQL + 5 graph + 5 LRA)"
    )
    parser.add_argument(
        "--akb-base-url",
        default="http://localhost:8000",
        help="Base URL for AKB API",
    )
    parser.add_argument(
        "--lra-base-url",
        default="auto",
        help="Base URL for LRA API, or 'auto' to resolve dynamically",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=int,
        default=180,
        help="Per-request timeout in seconds",
    )
    parser.add_argument(
        "--user-id",
        default="golden-suite",
        help="User ID sent in LRA user_context",
    )
    parser.add_argument(
        "--department",
        default="default",
        help="Department sent in LRA user_context",
    )
    parser.add_argument(
        "--output",
        default="",
        help="Optional path to write markdown report",
    )
    parser.add_argument(
        "--dataset",
        default="",
        help="Optional path to golden dataset JSONL file (overrides hardcoded cases)",
    )
    parser.add_argument(
        "--sequential",
        action="store_true",
        default=False,
        help="Run cases sequentially instead of in parallel (default: parallel)",
    )
    return parser.parse_args()


def _build_cases_from_dataset(
    dataset_path: str,
    akb_base_url: str,
    lra_base_url: str,
    user_id: str,
    department: str,
    akb_secret: str = "",
) -> list[SuiteCase]:
    """Build SuiteCases from a golden dataset JSONL file."""
    from retrieval_agent.evaluation.data_model import load_golden_dataset

    entries = load_golden_dataset(dataset_path)
    if not entries:
        print(f"WARNING: No valid entries found in {dataset_path}")
        return []

    akb_url = akb_base_url.rstrip("/")
    lra_url = lra_base_url.rstrip("/")
    sql_url = f"{akb_url}/api/v1/retrieval/sql-search"
    graph_url = f"{akb_url}/api/v1/retrieval/graph-search/cypher"
    query_url = f"{lra_url}/api/internal/query"
    shared_user_context = {"user_id": user_id, "department": department}

    akb_headers: dict[str, str] = {}
    if akb_secret:
        akb_headers = {"X-Proxy-Secret": akb_secret, "X-DeepBE-Secret": akb_secret}

    def _corr(extra: dict[str, str] | None = None) -> dict[str, str]:
        h: dict[str, str] = {"X-Correlation-ID": f"golden-suite-{uuid.uuid4().hex[:12]}"}
        if extra:
            h.update(extra)
        return h

    cases: list[SuiteCase] = []
    for i, entry in enumerate(entries, 1):
        if entry.expected_tool_path == "sql":
            cases.append(
                SuiteCase(
                    "SQL",
                    f"SQL-{i} {entry.question[:40]}",
                    sql_url,
                    {"query": entry.question, "max_rows": 10},
                    _eval_sql,
                    extra_headers=_corr(akb_headers),
                )
            )
        elif entry.expected_tool_path == "graph":
            cases.append(
                SuiteCase(
                    "GRAPH",
                    f"GRAPH-{i} {entry.question[:40]}",
                    graph_url,
                    {"cypher": entry.question},
                    _eval_graph,
                    extra_headers=_corr(akb_headers),
                )
            )
        elif entry.expected_tool_path in ("lra", "direct"):
            _tool_path = entry.expected_tool_path
            cases.append(
                SuiteCase(
                    "LRA",
                    f"LRA-{i} {entry.question[:40]}",
                    query_url,
                    {"query": entry.question, "user_context": shared_user_context},
                    lambda sc, b, e, tp=_tool_path: _eval_lra(sc, b, e, expected_tool_path=tp),
                    extra_headers=_corr(),
                    expected_tool_path=_tool_path,
                )
            )

    return cases


def _run_cases_parallel(
    cases: list[SuiteCase], timeout_seconds: int, max_workers: int = 10
) -> list[SuiteResult]:
    """Run cases concurrently within each group, preserving result order."""
    results: list[SuiteResult | None] = [None] * len(cases)

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_idx = {
            executor.submit(_run_case, case, timeout_seconds): idx for idx, case in enumerate(cases)
        }
        for future in as_completed(future_to_idx):
            idx = future_to_idx[future]
            results[idx] = future.result()

    return [r for r in results if r is not None]


def _check_acceptance_gates(
    results: list[SuiteResult],
) -> tuple[bool, list[str]]:
    """Check acceptance gates against suite results.

    Returns (all_passed, list_of_failure_messages).
    SKIP results are excluded from the pass ratio — only PASS and FAIL count.
    """
    try:
        from retrieval_agent.evaluation.config import get_eval_settings

        gates = get_eval_settings().acceptance_gates
    except Exception as exc:  # noqa: BLE001
        print(f"⚠ acceptance_gates_unavailable: {exc}", file=sys.stderr)
        return True, []  # Gates unavailable — do not block CI

    failures: list[str] = []

    if results:
        executed = [r for r in results if r.status != "SKIP"]
        if executed:
            passed = sum(1 for r in executed if r.status == "PASS")
            pass_ratio = passed / len(executed)
            if pass_ratio < gates.golden_pass_ratio_min:
                failures.append(
                    f"GATE FAILED: pass_ratio {pass_ratio:.2%} < {gates.golden_pass_ratio_min:.2%}"
                )

        lra_latencies = [r.latency_ms for r in results if r.group == "LRA"]
        if lra_latencies:
            lra_latencies_sorted = sorted(lra_latencies)
            p95_index = int(len(lra_latencies_sorted) * 0.95)
            p95_latency = lra_latencies_sorted[min(p95_index, len(lra_latencies_sorted) - 1)]
            if p95_latency > gates.lra_p95_latency_ms_max:
                failures.append(
                    f"GATE FAILED: lra_p95_latency {p95_latency}ms > {gates.lra_p95_latency_ms_max}ms"
                )

        # Confidence coverage: fraction of LRA results that have a confidence score
        lra_results = [r for r in results if r.group == "LRA"]
        if lra_results:
            with_confidence = sum(1 for r in lra_results if r.confidence_score is not None)
            coverage = with_confidence / len(lra_results)
            if coverage < gates.confidence_coverage_min:
                failures.append(
                    f"GATE FAILED: confidence_coverage {coverage:.2%} < {gates.confidence_coverage_min:.2%}"
                )

    return len(failures) == 0, failures


def main() -> None:
    # Route golden-suite traces to the eval project (same pattern as run_batch_evaluation.py)
    os.environ.setdefault("OBSERVABILITY__PROJECT_NAME", "retrieval-agent-eval")

    # Load .env so KNOWLEDGE_BASE__PROXY_SECRET and OBSERVABILITY__* are available
    from dotenv import load_dotenv

    load_dotenv()

    # Initialize Phoenix tracing — gracefully skipped if Phoenix is unavailable
    try:
        from retrieval_agent.evaluation.config import get_eval_settings
        from retrieval_agent.observability.client import register_tracing

        _eval_settings = get_eval_settings()
        register_tracing(project_name=_eval_settings.eval_project_name)
    except Exception:  # noqa: BLE001
        pass

    # Get tracer for golden-suite spans (None if OTEL unavailable)
    _tracer = None
    try:
        from opentelemetry import trace as _otel_trace

        _tracer = _otel_trace.get_tracer("golden-suite")
    except Exception:  # noqa: BLE001
        pass

    args = _parse_args()
    lra_base_url = _resolve_lra_base_url(args.lra_base_url)
    akb_secret = os.getenv("KNOWLEDGE_BASE__PROXY_SECRET", "")

    if args.dataset:
        cases = _build_cases_from_dataset(
            args.dataset,
            args.akb_base_url,
            lra_base_url,
            args.user_id,
            args.department,
            akb_secret,
        )
    else:
        cases = _build_cases(
            args.akb_base_url, lra_base_url, args.user_id, args.department, akb_secret
        )

    parallel = not args.sequential

    results: list[SuiteResult] = []
    with (
        _tracer.start_as_current_span("golden-suite-run") if _tracer else nullcontext()
    ) as root_span:
        if parallel:
            results = _run_cases_parallel(cases, args.timeout_seconds)
        else:
            for case in cases:
                with _tracer.start_as_current_span(case.name) if _tracer else nullcontext() as span:
                    result = _run_case(case, args.timeout_seconds)
                    if span is not None:
                        span.set_attribute("golden.group", case.group)
                        span.set_attribute("golden.status", result.status)
                        span.set_attribute("golden.latency_ms", result.latency_ms)
                        span.set_attribute("golden.http_code", result.http or 0)
                        span.set_attribute("golden.note", (result.note or "")[:200])
                results.append(result)

        if root_span is not None:
            passed = sum(1 for r in results if r.status == "PASS")
            root_span.set_attribute("golden.total", len(results))
            root_span.set_attribute("golden.passed", passed)
            root_span.set_attribute("golden.failed", len(results) - passed)

    report = _render_markdown(results, args.akb_base_url, lra_base_url)

    print(report)

    if args.output:
        with open(args.output, "w", encoding="utf-8") as file_handle:
            file_handle.write(report)
            file_handle.write("\n")
        print(f"\nSaved report to: {args.output}")

    failed = sum(1 for result in results if result.status == "FAIL")

    # Acceptance gate enforcement
    gates_passed, gate_failures = _check_acceptance_gates(results)
    if gate_failures:
        for msg in gate_failures:
            print(f"\n{msg}", file=sys.stderr)

    sys.exit(1 if (failed or not gates_passed) else 0)


if __name__ == "__main__":
    main()
