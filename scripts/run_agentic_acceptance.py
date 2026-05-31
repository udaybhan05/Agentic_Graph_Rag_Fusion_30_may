#!/usr/bin/env python3
"""Run acceptance gates for the upgraded agentic workflow.

This script evaluates:
1. Golden suite pass ratio.
2. LRA p95 latency.
3. Confidence coverage (metadata.confidence != unavailable).
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import statistics
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Protocol, cast

import yaml  # type: ignore[import-untyped]

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent


class SuiteResultLike(Protocol):
    """Shape required from golden suite results."""

    group: str
    status: str
    latency_ms: int
    note: str


def _load_golden_module():
    """Load golden_query_suite.py as a module without package imports."""
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    return importlib.import_module("scripts.golden_query_suite")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run agentic acceptance gates.")
    parser.add_argument("--akb-base-url", default="http://localhost:8000")
    parser.add_argument("--lra-base-url", default="http://localhost:8005")
    parser.add_argument("--timeout-seconds", type=int, default=420)
    parser.add_argument("--user-id", default="acceptance-suite")
    parser.add_argument("--department", default="default")
    return parser.parse_args()


def _p95(values: list[int]) -> int:
    """Compute integer p95."""
    if not values:
        return 0
    sorted_values = sorted(values)
    idx = int(round(0.95 * (len(sorted_values) - 1)))
    return sorted_values[idx]


def _run_golden_cases(args: argparse.Namespace) -> list[object]:
    golden = _load_golden_module()
    akb_secret = os.getenv("KNOWLEDGE_BASE__PROXY_SECRET", "")
    cases = golden._build_cases(
        args.akb_base_url, args.lra_base_url,
        args.user_id, args.department, akb_secret,
    )
    return cast(
        list[object],
        golden._run_cases_parallel(cases, args.timeout_seconds),
    )


def _load_acceptance_gates() -> tuple[float, int, float]:
    """Load acceptance gate thresholds from configs/evaluation.yaml."""
    config_path = Path(__file__).resolve().parent.parent / "configs" / "evaluation.yaml"
    if not config_path.exists():
        return 1.0, 15000, 0.8

    with open(config_path, encoding="utf-8") as file_handle:
        data = yaml.safe_load(file_handle) or {}
    gates = data.get("acceptance_gates", {}) if isinstance(data, dict) else {}
    golden_pass_ratio_min = float(gates.get("golden_pass_ratio_min", 1.0))
    lra_p95_latency_ms_max = int(
        os.getenv(
            "ACCEPTANCE__LRA_P95_LATENCY_MS_MAX",
            gates.get("lra_p95_latency_ms_max", 15000),
        )
    )
    confidence_coverage_min = float(gates.get("confidence_coverage_min", 0.8))
    return golden_pass_ratio_min, lra_p95_latency_ms_max, confidence_coverage_min


def _check_lra_llm_health(lra_base_url: str, timeout_seconds: int) -> tuple[bool, str]:
    """Preflight LRA health with LLM check enabled."""
    url = f"{lra_base_url.rstrip('/')}/api/internal/health?check_llm=true"
    req = urllib.request.Request(url, headers={"Content-Type": "application/json"})
    health_timeout_seconds = max(timeout_seconds, 60)
    try:
        with urllib.request.urlopen(req, timeout=health_timeout_seconds) as response:
            body = json.loads(response.read().decode("utf-8"))
            llm = body.get("llm", {}) if isinstance(body, dict) else {}
            connected = llm.get("connected")
            if connected is True:
                return True, "LLM health check passed"
            status = str(llm.get("status", "")).lower()
            if status in ("ok", "healthy", "connected", "ready"):
                return True, "LLM health check passed"
            return False, f"LLM unhealthy: {llm}"
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")
        return False, f"LRA health HTTP {exc.code}: {detail[:200]}"
    except Exception as exc:  # noqa: BLE001
        return False, f"LRA health check failed: {type(exc).__name__}: {exc}"


def main() -> None:
    args = _parse_args()
    # Resolve 'auto' LRA URL using the same logic as golden_query_suite.py
    golden = _load_golden_module()
    args.lra_base_url = golden._resolve_lra_base_url(args.lra_base_url)
    golden_pass_ratio_min, lra_p95_latency_ms_max, confidence_coverage_min = (
        _load_acceptance_gates()
    )
    llm_ok, llm_reason = _check_lra_llm_health(args.lra_base_url, args.timeout_seconds)
    if not llm_ok:
        print("== Agentic Acceptance Gates ==")
        print(f"Preflight failed: {llm_reason}")
        print(
            "Action: fix LLM connectivity for the running LRA (model/region/auth), "
            "then restart LRA and rerun acceptance."
        )
        sys.exit(1)

    results = cast(list[SuiteResultLike], _run_golden_cases(args))

    # ── Per-case results table (always printed for CI visibility) ──
    print("== Per-Case Results ==")
    print(f"{'Group':<6} {'Case':<30} {'Status':<6} {'HTTP':>5} {'Latency':>9}  Note")
    print("-" * 100)
    for item in results:
        http_str = str(getattr(item, "http", "-") or "-")
        print(
            f"{item.group:<6} {item.name:<30} {item.status:<6} {http_str:>5} "
            f"{item.latency_ms:>7}ms  {item.note}"
        )
    print()

    applicable_results = [
        item
        for item in results
        if not (
            item.group == "SQL"
            and "unsupported_shape" in item.note
        )
    ]
    quality_results = [
        item for item in applicable_results if item.status not in ("SKIP", "SLOW")
    ]
    quality_total = len(quality_results)
    passed = sum(1 for item in quality_results if item.status == "PASS")
    pass_ratio = (passed / quality_total) if quality_total else 0.0

    lra_results = [item for item in results if item.group == "LRA"]
    lra_latencies = [item.latency_ms for item in lra_results]
    lra_p95 = _p95(lra_latencies)
    lra_mean = round(statistics.mean(lra_latencies), 2) if lra_latencies else 0.0
    lra_latency_hits = sum(1 for latency in lra_latencies if latency <= lra_p95_latency_ms_max)
    lra_latency_total = len(lra_latencies)
    lra_latency_hit_rate = (lra_latency_hits / lra_latency_total) if lra_latency_total else 0.0
    lra_slow_count = sum(1 for item in lra_results if item.status == "SLOW")

    lra_with_confidence = [
        item for item in lra_results
        if getattr(item, "confidence_score", None) is not None
    ]
    confidence_total = len(lra_results)
    covered = len(lra_with_confidence)
    confidence_coverage = (covered / confidence_total) if confidence_total else 0.0

    print("== Agentic Acceptance Gates ==")
    print(
        "Golden pass ratio: "
        f"{pass_ratio:.2%} ({passed}/{quality_total}, min {golden_pass_ratio_min:.2%})"
    )
    print(f"LRA p95 latency: {lra_p95} ms (max {lra_p95_latency_ms_max} ms)")
    print(f"LRA mean latency: {lra_mean} ms")
    print(
        "LRA latency SLO hit rate: "
        f"{lra_latency_hit_rate:.2%} ({lra_latency_hits}/{lra_latency_total}), "
        f"slow_count={lra_slow_count}"
    )
    print(
        "Confidence coverage: "
        f"{confidence_coverage:.2%} ({covered}/{confidence_total}, min {confidence_coverage_min:.2%})"
    )

    # ── Detailed failure diagnostics ──
    failed_items = [item for item in results if item.status in ("FAIL",)]
    if failed_items:
        print()
        print("== Failed Case Details ==")
        for item in failed_items:
            http_str = str(getattr(item, "http", "N/A") or "N/A")
            print(f"  [{item.group}] {item.name}: HTTP {http_str} — {item.note}")

    failures: list[str] = []
    if pass_ratio < golden_pass_ratio_min:
        failures.append("golden_pass_ratio")
    if lra_p95 > lra_p95_latency_ms_max:
        failures.append("lra_p95_latency")
    if confidence_coverage < confidence_coverage_min:
        failures.append("confidence_coverage")

    if failures:
        print(f"\nFAILED gates: {', '.join(failures)}")
        sys.exit(1)

    print("\nAll acceptance gates passed.")
    sys.exit(0)


if __name__ == "__main__":
    main()
