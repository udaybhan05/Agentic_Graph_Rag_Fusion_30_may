"""Pre-implementation validation gate for spec 020 (tasks.md T052).

Pulls recent finalize spans from Phoenix, filters to low-quality turns,
categorises each by failure mode, and writes a summary report. See
spec.md §Pre-implementation gate for the acceptance criterion.

Run:
    kubectl port-forward service/phoenix 6006:6006 -n ignition-internal &
    CHECKPOINTER__BACKEND=memory uv run python \\
        specs/020-tool-lane-selection/scripts/run_pre_impl_gate.py
"""

from __future__ import annotations

import json
import os
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from phoenix.client import Client
from phoenix.client.types.spans import SpanFilter, SpanQuery

ROOT = Path(__file__).resolve().parents[3]
OUT = Path(__file__).resolve().parent.parent / "pre-implementation-gate-results.md"

PHOENIX_URL = os.environ.get("OBSERVABILITY__ENDPOINT", "http://localhost:6006")
PROJECT = os.environ.get("PHOENIX_PROJECT", "retrieval-agent")
WINDOW_DAYS = int(os.environ.get("WINDOW_DAYS", "14"))
TARGET_SAMPLE = int(os.environ.get("TARGET_SAMPLE", "100"))

INTERNAL_TOOL_PREFIXES = ("emagine_", "personal_", "domain_")
WEB_TOOL_PREFIXES = ("perplexity_", "tavily_", "web_")
UTILITY_TOOLS = {
    "analyze_and_plan",
    "mermaid_chart",
    "date_time",
    "currency_converter",
    "summarize",
    "think",
    "request_clarification",
}

RECENCY_HINTS = (
    "news",
    "latest",
    "recent",
    "today",
    "current",
    "trend",
    "market",
    "perception",
    "perceiv",
    "press",
    "headline",
    "review",
    "sentiment",
    "what's going on",
    "what is going on",
)
SELF_REFERENCE_HINTS = (
    "you said",
    "your answer",
    "rephrase",
    "simplify",
    "above",
    "previous",
    "what did you mean",
    "the response",
    "last answer",
)


def _paradigms(tools: list[str]) -> set[str]:
    out: set[str] = set()
    for t in tools:
        if t in UTILITY_TOOLS:
            continue
        if t.startswith(INTERNAL_TOOL_PREFIXES):
            out.add("INTERNAL_KB")
        elif t.startswith(WEB_TOOL_PREFIXES):
            out.add("WEB")
        else:
            out.add("OTHER")
    return out


def _has_hint(text: str, hints: tuple[str, ...]) -> bool:
    lower = text.lower()
    return any(h in lower for h in hints)


def _categorise(row: dict[str, Any]) -> tuple[str, str]:
    """Return (category, rationale) per spec.md §Pre-implementation gate.

    Categories:
      a) wrong lane                 — the failure this feature targets
      b) within-paradigm wrong tool — wrong tool choice inside the right paradigm
      c) synthesis failure          — right paradigm and rich retrieval, bad answer
      d) upstream data quality      — right paradigm but retrieval returned nothing
      e) unclear user intent        — agent called request_clarification
    """
    tools: list[str] = row["tool_sequence"]
    paradigms = _paradigms(tools)
    query = row["query"]
    confidence = row["confidence"]
    grounding = row["grounding"]
    source_count = row.get("source_count", 0) or 0
    tool_rounds = row.get("tool_rounds", 0) or 0

    if "request_clarification" in tools:
        return "e_unclear_intent", "agent emitted request_clarification"

    is_selfref = _has_hint(query, SELF_REFERENCE_HINTS)
    is_recency = _has_hint(query, RECENCY_HINTS)
    # Internal-entity signal: mentions of KB-native terms. Not exhaustive;
    # a deployment-aware check would use instance_metadata vocabulary.
    is_internal_entity = any(
        k in query.lower()
        for k in (
            "emagine",
            "org chart",
            "org structure",
            "organigram",
            "employee",
            "employees",
            "role",
            "roles",
            "rate",
            "rates",
            "department",
            "consultant",
            "ceo",
            "cto",
            "cfo",
            "client",
            "contract",
            "contracts",
            "bid",
            "bids",
        )
    )

    if is_selfref and tool_rounds > 0:
        return "a_wrong_lane", "self-reference query received tools (over-retrieval)"

    if is_recency and paradigms == {"INTERNAL_KB"}:
        return "a_wrong_lane", "recency-flavoured query served only internal (missed web)"

    if is_recency and paradigms == {"WEB"} and is_internal_entity:
        return "a_wrong_lane", "internal-entity + recency served only web (missed internal)"

    # Over-retrieval: WEB tools called on a clearly-internal query with no
    # outside-world framing. This is the most common wrong-lane pattern seen
    # in the DEV traces — e.g. "who is the ceo of emagine" fanning out both
    # internal KB and perplexity_search for no good reason.
    if "WEB" in paradigms and is_internal_entity and not is_recency:
        return "a_wrong_lane", "web tool invoked on internal-shaped query (over-retrieval)"

    # Under-retrieval: the agent retrieved zero paradigms on a substantive
    # knowledge-shaped query — should have called an internal tool.
    if tool_rounds == 0 and is_internal_entity:
        return "a_wrong_lane", "internal-entity query with zero tool rounds (under-retrieval)"

    if tool_rounds == 0 and len(query) > 40 and query.strip().endswith("?"):
        return "a_wrong_lane", "knowledge-shaped query with zero tool rounds"

    if tool_rounds > 0 and source_count == 0:
        return "d_upstream_data", f"{tool_rounds} rounds but zero sources returned"

    if tool_rounds > 0 and source_count > 0 and grounding in ("unsupported",):
        return "c_synthesis", "rich retrieval but grounding=unsupported"

    if tool_rounds > 0 and source_count > 0 and confidence == "low":
        return "c_synthesis", "rich retrieval but confidence=low"

    if tool_rounds > 0 and source_count > 0 and confidence == "medium" and grounding == "partial":
        # Could be wrong paradigm OR wrong tool within paradigm OR weak synthesis;
        # without a lane prediction we cannot disambiguate. Default to b.
        return "b_within_paradigm", "partial grounding with mixed paradigms — attribution uncertain"

    return "b_within_paradigm", "no strong signal in any bucket"


def _extract_rows(df) -> list[dict[str, Any]]:
    """Parse execution_meta from the finalize span's attributes.output.value.

    Phoenix's filtered SpanQuery returns a minimal column projection, so
    the full ``attributes.retrieval_agent`` dict is not available — but
    ``attributes.output.value`` carries the same signal as JSON.
    """
    rows: list[dict[str, Any]] = []
    for _, r in df.iterrows():
        out_raw = r.get("attributes.output.value")
        if not isinstance(out_raw, str):
            continue
        try:
            out = json.loads(out_raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(out, dict):
            continue
        em = out.get("execution_meta", {}) or {}
        # Proxy user intent via the first search query the agent emitted.
        sqs = em.get("search_queries", []) or []
        first = sqs[0] if isinstance(sqs, list) and sqs and isinstance(sqs[0], dict) else {}
        query = first.get("query", "") if first else ""

        # Recover tool list from search_queries (definitive) rather than the
        # stringified ``tool_sequence`` field which may not be present.
        tool_sequence: list[str] = []
        if isinstance(sqs, list):
            tool_sequence = [
                sq.get("tool", "") for sq in sqs if isinstance(sq, dict) and sq.get("tool")
            ]

        rows.append(
            {
                "trace_id": r.get("context.trace_id", ""),
                "start_time": str(r.get("start_time", "")),
                "query": query or "",
                "tool_sequence": tool_sequence,
                "tool_rounds": em.get("tool_rounds", 0),
                "confidence": em.get("confidence", ""),
                "grounding": em.get("grounding", ""),
                "intent_type": em.get("intent_type", ""),
                "source_count": em.get("source_count", 0),
            }
        )
    return rows


def _paginated_pull(client: Client, filter_cond: str, window_days: int):
    """Day-by-day pull to avoid Phoenix wide-window timeouts."""
    import pandas as pd

    end = datetime.now(UTC)
    q = SpanQuery(_filter=SpanFilter(condition=filter_cond))
    dfs = []
    for d in range(window_days):
        stop = end - timedelta(days=d)
        start = end - timedelta(days=d + 1)
        try:
            dfi = client.spans.get_spans_dataframe(
                project_identifier=PROJECT,
                start_time=start,
                end_time=stop,
                query=q,
                limit=500,
            )
        except Exception as e:
            print(f"  day -{d + 1}: ERROR {type(e).__name__}: {str(e)[:60]}")
            continue
        if len(dfi):
            dfs.append(dfi)
    if not dfs:
        return None
    return pd.concat(dfs, ignore_index=True)


def _extract_user_queries(df_langgraph) -> dict[str, str]:
    """Map trace_id -> raw user message from the LangGraph root span."""
    out: dict[str, str] = {}
    for _, r in df_langgraph.iterrows():
        tid = r.get("context.trace_id", "")
        inp = r.get("attributes.input.value")
        if not isinstance(inp, str) or not tid:
            continue
        try:
            parsed = json.loads(inp)
        except json.JSONDecodeError:
            continue
        # Prefer the "query" top-level field if present
        q = parsed.get("query", "") if isinstance(parsed, dict) else ""
        if not q and isinstance(parsed, dict):
            for m in parsed.get("messages", []) or []:
                if isinstance(m, dict) and m.get("type") == "human":
                    q = m.get("content", "")
                    break
        if q:
            # Keep only the FIRST observation per trace_id (earliest turn)
            out.setdefault(tid, q)
    return out


def main() -> None:
    client = Client(base_url=PHOENIX_URL)
    client._client.timeout = httpx.Timeout(60.0)

    print(f"Pulling finalize spans from '{PROJECT}', day-by-day for last {WINDOW_DAYS} days...")
    df = _paginated_pull(client, "name == 'finalize'", WINDOW_DAYS)
    if df is None:
        print("no finalize data; aborting")
        return
    print(f"  total finalize: {len(df)} spans")

    print("Pulling LangGraph root spans for user-query recovery...")
    df_lg = _paginated_pull(client, "name == 'LangGraph'", WINDOW_DAYS)
    user_q_map: dict[str, str] = _extract_user_queries(df_lg) if df_lg is not None else {}
    print(f"  recovered user queries for {len(user_q_map)} traces")

    rows = _extract_rows(df)
    print(f"  extracted {len(rows)} with parseable execution metadata")
    # Overlay real user queries where available
    for r in rows:
        real_q = user_q_map.get(r["trace_id"])
        if real_q:
            r["query"] = real_q

    # Filter to low-quality turns
    low = [
        r
        for r in rows
        if r["confidence"] in ("low", "medium")
        or r["grounding"] in ("partial", "unsupported", "not_applicable")
    ]
    # Keep only substantive turns (tool_rounds >= 0 regardless; filter out conversational)
    low = [r for r in low if r["intent_type"] != "conversational"]
    print(f"  low-quality substantive: {len(low)}")

    # Cap at TARGET_SAMPLE
    sample = low[:TARGET_SAMPLE]

    # Categorise
    counts: Counter[str] = Counter()
    examples: dict[str, list[dict]] = {}
    for r in sample:
        cat, why = _categorise(r)
        r["category"] = cat
        r["rationale"] = why
        counts[cat] += 1
        examples.setdefault(cat, []).append(r)

    total = sum(counts.values()) or 1
    a_pct = counts["a_wrong_lane"] / total * 100

    # Write results
    lines = [
        "# Pre-Implementation Gate Results — Tool Lane Selection (spec 020 T052)",
        "",
        f"**Run**: {datetime.now(UTC).isoformat(timespec='seconds')}",
        f"**Source**: Phoenix DEV-INTERNAL (`{PROJECT}` project, last {WINDOW_DAYS} days)",
        f"**Finalize spans pulled**: {len(df)}",
        f"**Parseable with execution metadata**: {len(rows)}",
        f"**Low-quality substantive subset**: {len(low)}",
        f"**Categorised sample**: {len(sample)}",
        "",
        "## Acceptance gate",
        "",
        "Per spec.md §Pre-implementation gate: **≥40% of low-quality failures must be category (a) wrong lane** for this plan to proceed into Phase 2.",
        "",
        f"**Observed: {a_pct:.1f}% (a_wrong_lane)** — gate **{'PASSED' if a_pct >= 40 else 'FAILED' if a_pct < 30 else 'MARGINAL (30-40%)'}**",
        "",
        "If PASSED → proceed to Phase 2 (T005 onwards) with confidence that this plan targets the dominant failure mode.",
        "If MARGINAL → ship Phase 1a (shadow) only to gather more data before committing to enforcement.",
        "If FAILED → defer this plan; re-scope to the dominant failure category.",
        "",
        "## Category distribution",
        "",
        "| Category | Count | % | Meaning |",
        "|---|---|---|---|",
    ]
    meanings = {
        "a_wrong_lane": "the failure this feature targets",
        "b_within_paradigm": "wrong tool inside the right paradigm (Phase 2 territory)",
        "c_synthesis": "rich retrieval but bad answer (judge's domain)",
        "d_upstream_data": "retrieval returned nothing (AKB data-quality issue)",
        "e_unclear_intent": "agent called request_clarification (intentional)",
    }
    for cat in [
        "a_wrong_lane",
        "b_within_paradigm",
        "c_synthesis",
        "d_upstream_data",
        "e_unclear_intent",
    ]:
        n = counts.get(cat, 0)
        pct = n / total * 100 if total else 0
        lines.append(f"| {cat} | {n} | {pct:.1f}% | {meanings[cat]} |")

    lines += [
        "",
        "## Sample evidence (first 3 per category)",
        "",
        "Automated heuristic categorisation — spot-check recommended before acting on the distribution.",
        "",
    ]
    for cat, items in examples.items():
        lines.append(f"### {cat}")
        lines.append("")
        for ex in items[:3]:
            lines.append(
                f"- trace={ex['trace_id'][:16]}… confidence={ex['confidence']} grounding={ex['grounding']} rounds={ex['tool_rounds']} tools={ex['tool_sequence']}"
            )
            q = (ex["query"] or "").replace("\n", " ")[:140]
            lines.append(f"  - query: `{q}`")
            lines.append(f"  - rationale: {ex['rationale']}")
        lines.append("")

    lines += [
        "## Caveats",
        "",
        "- Source is DEV-INTERNAL Phoenix; DEV traffic is not fully representative of production load. QA-INTERNAL would be better evidence.",
        "- Categorisation is heuristic (regex + paradigm mapping). Category (b) in particular is a fallback bucket when no other heuristic fires — the real within-paradigm distribution likely differs.",
        "- No ground-truth lane labels exist yet; this gate measures whether category (a) is plausibly dominant, not whether the eventual classifier will catch every (a).",
        "- Low-quality filter is `confidence in {low,medium} OR grounding in {partial,unsupported,not_applicable}`. The `medium` inclusion is deliberate — today's flat `(medium, partial)` fallback in finalize masks genuinely-weak turns.",
        "",
        "## Next step",
        "",
        f"{'Proceed to T005 (Phase 2 foundational work).' if a_pct >= 40 else 'Hold on Phase 2; discuss with user before continuing.'}",
        "",
    ]
    OUT.write_text("\n".join(lines))
    print(f"\nWrote: {OUT}")
    print(f"\nCategory distribution: {dict(counts)}")
    print(
        f"Gate result: a_wrong_lane = {a_pct:.1f}%  —  {'PASS' if a_pct >= 40 else 'FAIL/MARGINAL'}"
    )


if __name__ == "__main__":
    main()
