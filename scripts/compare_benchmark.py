"""Compare two graph-search benchmark runs against fixed regression gates.

Usage::

    python scripts/compare_benchmark.py baseline.json after.json

Both files are the per-question JSON emitted by
``scripts/run_graph_multihop_benchmark.py``. Gates:

- grounded-answer rate must improve by at least 30 percentage points;
- repair-loop rate must drop by at least 50 percent (relative);
- p50 latency must drop by at least 20 percent (relative).

Exits 0 when every gate passes; non-zero with a summary table otherwise.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Any


def _load(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise SystemExit(f"{path}: expected a JSON list")
    return data


def _rate(entries: list[dict[str, Any]], key: str) -> float:
    if not entries:
        return 0.0
    return sum(1 for e in entries if e.get(key)) / len(entries)


def _p50(entries: list[dict[str, Any]], key: str) -> float:
    values = [float(e[key]) for e in entries if isinstance(e.get(key), int | float)]
    if not values:
        return 0.0
    return statistics.median(values)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("after", type=Path)
    args = parser.parse_args()

    baseline = _load(args.baseline)
    after = _load(args.after)

    base_grounded = _rate(baseline, "grounded_answer")
    after_grounded = _rate(after, "grounded_answer")
    grounded_delta_pp = (after_grounded - base_grounded) * 100.0

    base_repair = _rate(baseline, "hit_repair_loop")
    after_repair = _rate(after, "hit_repair_loop")
    repair_drop_rel = 0.0 if base_repair == 0 else (base_repair - after_repair) / base_repair

    base_p50 = _p50(baseline, "latency_ms")
    after_p50 = _p50(after, "latency_ms")
    latency_drop_rel = 0.0 if base_p50 == 0 else (base_p50 - after_p50) / base_p50

    grounded_ok = grounded_delta_pp >= 30.0
    repair_ok = repair_drop_rel >= 0.50
    latency_ok = latency_drop_rel >= 0.20

    rows = [
        (
            "grounded-answer rate (>=+30pp)",
            f"{base_grounded:.2%}",
            f"{after_grounded:.2%}",
            f"{grounded_delta_pp:+.1f} pp",
            "PASS" if grounded_ok else "FAIL",
        ),
        (
            "repair-loop rate (-50% relative)",
            f"{base_repair:.2%}",
            f"{after_repair:.2%}",
            f"{repair_drop_rel:+.1%}",
            "PASS" if repair_ok else "FAIL",
        ),
        (
            "p50 latency (-20% relative)",
            f"{base_p50:.0f} ms",
            f"{after_p50:.0f} ms",
            f"{latency_drop_rel:+.1%}",
            "PASS" if latency_ok else "FAIL",
        ),
    ]
    widths = [max(len(r[i]) for r in rows) for i in range(5)]
    for row in rows:
        print("  ".join(cell.ljust(w) for cell, w in zip(row, widths, strict=True)))

    return 0 if (grounded_ok and repair_ok and latency_ok) else 1


if __name__ == "__main__":
    sys.exit(main())
