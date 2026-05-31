"""Spec 020 T048 — provenance audit for the tool_lane golden dataset.

Asserts the invariants declared in spec.md FR-018 and clarification
C-003: at least 60% of cases must carry ``source: production_trace``,
and every case must list at least two independent authors (once the
production-trace replacement in T047 lands).

Exit codes:
  0  — all invariants pass
  1  — invariants violated (details printed)
  2  — dataset file missing or unparseable

Run::

    uv run python scripts/lane_dataset_provenance_check.py
"""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

import yaml

DATASET = Path(__file__).resolve().parents[1] / "tests" / "golden" / "datasets" / "tool_lane.yaml"
MIN_PRODUCTION_TRACE_FRACTION = 0.60
MIN_AUTHORS_PER_CASE = 2


def main() -> int:
    if not DATASET.exists():
        print(f"ERROR: dataset file missing: {DATASET}")
        return 2

    try:
        raw = yaml.safe_load(DATASET.read_text())
    except yaml.YAMLError as exc:
        print(f"ERROR: YAML parse failure: {exc}")
        return 2

    cases = raw.get("cases") or []
    if not cases:
        print("ERROR: dataset has zero cases.")
        return 2

    total = len(cases)
    source_counts = Counter(c.get("source", "<missing>") for c in cases)
    production = source_counts.get("production_trace", 0)
    pct = production / total if total else 0.0

    short_authors = [c["id"] for c in cases if len(c.get("authors") or []) < MIN_AUTHORS_PER_CASE]

    by_lane = Counter(c.get("expected_lane", "<missing>") for c in cases)
    by_category = Counter(c.get("category", "<missing>") for c in cases)
    dupe_ids = [cid for cid, n in Counter(c.get("id", "") for c in cases).items() if n > 1]

    print(f"Dataset: {DATASET}")
    print(f"  total cases:       {total}")
    print(f"  by lane:           {dict(by_lane)}")
    print(f"  source counts:     {dict(source_counts)}")
    print(f"  production share:  {pct:.1%}")
    print(f"  distinct IDs:      {len(cases) - len(dupe_ids)}")
    print(f"  categories:        {len(by_category)}")

    failures: list[str] = []
    if pct < MIN_PRODUCTION_TRACE_FRACTION:
        failures.append(
            f"production-trace provenance {pct:.1%} below "
            f"{MIN_PRODUCTION_TRACE_FRACTION:.0%} floor "
            f"({production}/{total} cases)"
        )
    if short_authors:
        failures.append(
            f"{len(short_authors)} case(s) with fewer than {MIN_AUTHORS_PER_CASE} "
            f"authors: {short_authors[:5]}{'...' if len(short_authors) > 5 else ''}"
        )
    if dupe_ids:
        failures.append(f"{len(dupe_ids)} duplicate IDs: {dupe_ids[:5]}")

    if failures:
        print("\n=== Provenance gate: FAIL ===")
        for f in failures:
            print(f"  - {f}")
        print(
            "\nThese invariants are spec-locked (FR-018 + clarification C-003). "
            "The Phase-3 seed is intentionally synthetic; the T047 follow-up "
            "replaces >=60% with anonymised production traces from the shadow-mode "
            "Phoenix data before enforcement."
        )
        return 1

    print("\n=== Provenance gate: PASS ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
