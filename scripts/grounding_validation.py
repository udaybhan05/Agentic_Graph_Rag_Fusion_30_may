"""Lightweight live grounding validation for /api/internal/query.

Run against a local running stack to verify:
- tools are being used (sources present when available),
- no-data requests are disclosed clearly (no hallucinated factual answer),
- responses stay grounded in tool outputs.
"""

from __future__ import annotations

import json
import time
import urllib.request
from dataclasses import dataclass

API_URL = "http://localhost:8005/api/internal/query"
TIMEOUT_SECONDS = 240


@dataclass(frozen=True)
class ValidationCase:
    name: str
    query: str
    expect_no_data_phrase: bool


CASES: list[ValidationCase] = [
    ValidationCase(
        name="sql_intent",
        query="Top 3 roles by avg rate for Senior in 2025",
        expect_no_data_phrase=False,
    ),
    ValidationCase(
        name="graph_intent",
        query="Who reports to whom in engineering leadership?",
        expect_no_data_phrase=False,
    ),
    ValidationCase(
        name="no_data_intent",
        query="What is the moonbase staffing plan in emagine data?",
        expect_no_data_phrase=True,
    ),
]


def _has_no_data_phrase(answer: str) -> bool:
    text = answer.lower()
    markers = ("no data", "no results", "not been ingested", "could not find")
    return any(marker in text for marker in markers)


def _run_case(case: ValidationCase, idx: int) -> tuple[bool, str]:
    payload = {
        "query": case.query,
        "conversation_id": f"grounding-suite-{idx}",
        "user_context": {"user_id": "grounding-suite", "department": "default", "role": "user"},
        "include_sources": True,
    }
    request = urllib.request.Request(
        API_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    start = time.perf_counter()
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        body = json.loads(response.read().decode("utf-8"))
    latency_ms = (time.perf_counter() - start) * 1000

    answer = body.get("answer", "")
    source_count = len(body.get("sources", []))
    no_data = _has_no_data_phrase(answer)

    # Core grounding gate:
    # - If sources are empty and answer does NOT disclose no-data => likely hallucination.
    hallucination_risk = source_count == 0 and not no_data
    no_data_mismatch = case.expect_no_data_phrase and not no_data

    passed = not hallucination_risk and not no_data_mismatch
    summary = (
        f"[{case.name}] latency_ms={latency_ms:.0f} "
        f"sources={source_count} no_data_phrase={no_data} pass={passed}"
    )
    return passed, summary


def main() -> int:
    print("Running grounding validation suite...")
    failures = 0

    for idx, case in enumerate(CASES, start=1):
        try:
            passed, summary = _run_case(case, idx)
            print(summary)
            if not passed:
                failures += 1
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(f"[{case.name}] ERROR: {type(exc).__name__}: {exc}")

    if failures:
        print(f"\nGrounding validation failed: {failures} case(s).")
        return 1

    print("\nGrounding validation passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

