"""Spec 020 T046 — Phoenix dashboard probe for tool-lane attributes.

Pulls recent finalize spans whose ``turn.flag_state`` is not null and
reports attribute-presence rates against the full catalogue in
``specs/020-tool-lane-selection/contracts/observability-attributes.md``.
Exits non-zero when any catalogue attribute is missing on more than
5 percent of the queried spans — the threshold silently-drifting
instrumentation breaks at.

Usage::

    kubectl port-forward service/phoenix 6006:6006 -n ignition-internal &
    uv run python scripts/phoenix_lane_dashboard_probe.py

Environment::

    OBSERVABILITY__ENDPOINT  Phoenix base URL (default http://localhost:6006)
    PHOENIX_PROJECT          Phoenix project name (default retrieval-agent)
    WINDOW_DAYS              Days of history to inspect (default 7)
    SAMPLE_LIMIT             Max spans to fetch per day (default 200)
    PRESENCE_FLOOR           Min fraction per attribute to PASS (default 0.95)

Exits with 1 if any attribute drops below ``PRESENCE_FLOOR``.
"""

from __future__ import annotations

import os
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

CATALOGUE = (
    "turn.flag_state",
    "turn.lane_predicted",
    "turn.lane_observed",
    "turn.lane_verifier_action",
    "turn.classifier_confidence",
    "turn.internal_entity_evidence",
    "turn.external_signal_evidence",
    "turn.classifier_evidence_mismatch",
    "turn.classifier_confidence_below_floor",
    "turn.hybrid_recovery_failed",
)


def _resolve_cfg() -> dict[str, Any]:
    return {
        "phoenix_url": os.environ.get("OBSERVABILITY__ENDPOINT", "http://localhost:6006").rstrip(
            "/"
        ),
        "project": os.environ.get("PHOENIX_PROJECT", "retrieval-agent"),
        "window_days": int(os.environ.get("WINDOW_DAYS", "7")),
        "sample_limit": int(os.environ.get("SAMPLE_LIMIT", "200")),
        "presence_floor": float(os.environ.get("PRESENCE_FLOOR", "0.95")),
    }


def _fetch_finalize_spans(cfg: dict[str, Any]):
    """Day-by-day pull to avoid server-side wide-window timeouts."""
    import pandas as pd
    from phoenix.client import Client
    from phoenix.client.types.spans import SpanFilter, SpanQuery

    # Strip any /v1/traces suffix from the collector endpoint so the client
    # hits the bare Phoenix host.
    base_url = cfg["phoenix_url"].split("/v1/")[0]
    client = Client(base_url=base_url)
    client._client.timeout = httpx.Timeout(60.0)

    q = SpanQuery(_filter=SpanFilter(condition="name == 'finalize'"))
    end = datetime.now(UTC)
    dfs = []
    print(f"Querying Phoenix {base_url!r} project={cfg['project']!r} window={cfg['window_days']}d")
    for d in range(cfg["window_days"]):
        stop = end - timedelta(days=d)
        start = end - timedelta(days=d + 1)
        try:
            dfi = client.spans.get_spans_dataframe(
                project_identifier=cfg["project"],
                start_time=start,
                end_time=stop,
                query=q,
                limit=cfg["sample_limit"],
            )
        except Exception as exc:  # noqa: BLE001
            print(f"  day -{d + 1}: ERROR {type(exc).__name__}: {str(exc)[:60]}")
            continue
        print(f"  day -{d + 1}: {len(dfi)} spans")
        if len(dfi):
            dfs.append(dfi)
    if not dfs:
        return None
    return pd.concat(dfs, ignore_index=True)


def _attr_present(row, attr_name: str) -> bool:
    """Heuristic — Phoenix may namespace attributes under 'attributes.'."""
    for candidate in (attr_name, f"attributes.{attr_name}"):
        val = row.get(candidate) if hasattr(row, "get") else None
        if val is None:
            continue
        # Empty strings / lists still count as "absent" per the contract.
        if isinstance(val, str) and val.strip() == "":
            continue
        return True
    return False


def main() -> int:
    cfg = _resolve_cfg()
    df = _fetch_finalize_spans(cfg)
    if df is None:
        print("No finalize spans returned — cannot probe.")
        return 1

    # Filter to spans that carry turn.flag_state — i.e., the feature is on.
    flag_col = None
    for candidate in ("turn.flag_state", "attributes.turn.flag_state"):
        if candidate in df.columns:
            flag_col = candidate
            break
    if flag_col is None:
        print(
            "turn.flag_state not present on any span — feature appears disabled "
            "OR observability not emitting. Nothing to probe."
        )
        return 0

    df = df[df[flag_col].notna() & (df[flag_col].astype(str) != "")]
    if df.empty:
        print("No finalize spans with turn.flag_state set — feature disabled on all.")
        return 0

    total = len(df)
    print(f"\nProbing {total} finalize spans with turn.flag_state populated.")
    presence_counts: Counter[str] = Counter()
    for _, row in df.iterrows():
        for attr in CATALOGUE:
            if _attr_present(row, attr):
                presence_counts[attr] += 1

    print("\nAttribute presence:")
    print("-" * 60)
    failures: list[str] = []
    for attr in CATALOGUE:
        n = presence_counts.get(attr, 0)
        rate = n / total if total else 0.0
        flag = "OK" if rate >= cfg["presence_floor"] else "FAIL"
        print(f"  {attr:46s} {rate:6.1%}  ({n}/{total})  {flag}")
        if rate < cfg["presence_floor"]:
            failures.append(attr)

    print("-" * 60)
    if failures:
        print(f"\n{len(failures)} attribute(s) below presence floor {cfg['presence_floor']:.0%}:")
        for f in failures:
            print(f"  - {f}")
        print(
            "\nLikely causes: finalize emission path skipped; span-kind filter dropped "
            "the finalize span; attribute-name drift during refactor."
        )
        return 1

    print(
        f"\nAll {len(CATALOGUE)} attributes present on "
        f"≥ {cfg['presence_floor']:.0%} of substantive turns — OK."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
