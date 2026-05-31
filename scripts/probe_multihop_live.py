"""Trace graph-search probes with full intermediate-step visibility.

Runs each probe against the live container, captures its structured
logs by ``X-Correlation-ID``, and renders a per-question timeline
showing every Cypher draft, execution, repair attempt, and envelope
snapshot. Designed for deep-dive validation rather than pass/fail
benchmarking.

Usage::

    python scripts/probe_multihop_live.py [--container retrieval-agent]
                                          [--limit-probes N]
                                          [--out /tmp/lra_probe_019.json]
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

# Sibling script import: promote ``scripts/`` onto ``sys.path`` so this
# module can be executed directly from the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from smoke_multihop_live import BASE, EMAGINE_TOOLS  # type: ignore[import-not-found]  # noqa: E402,I001


# Each probe is tagged with the behaviour it stresses. The trace renderer
# uses only ``id`` / ``q`` / ``claim`` — the claim is a label for the
# reader, not a machine-checked assertion.
PROBES: list[dict[str, str]] = [
    {
        "id": "P1",
        "claim": "variable-length",
        "q": "List every single person who ultimately reports up to Anders Gratte — "
             "direct reports, their reports, and so on.",
    },
    {
        "id": "P2",
        "claim": "multi-label-chain",
        "q": "Which offices house the people who report to the CFO of emagine?",
    },
    {
        "id": "P3",
        "claim": "variable-length",
        "q": "Is Lars Bloch connected to Michael Sargent in the org chart, and by how many reporting steps?",
    },
    {
        "id": "P4",
        "claim": "single-hop-regression",
        "q": "What is Michael Sargent's job title?",
    },
    {
        "id": "P5",
        "claim": "aggregation",
        "q": "How many people report directly to Lars Bloch?",
    },
    {
        "id": "P6",
        "claim": "fuzzy-entity",
        "q": "Who works under Lars Block at emagine?",
    },
    {
        "id": "P7",
        "claim": "non-existent-entity",
        "q": "Who reports to Xylophone Zonkers at emagine?",
    },
    {
        "id": "P8",
        "claim": "truncation",
        "q": "Give me every employee record in the entire emagine organisation with name, title, and office.",
    },
    {
        "id": "P9",
        "claim": "hop-cap",
        "q": "Trace the full chain of custody from the most junior engineer up to the Board of Directors, showing every reporting step.",
    },
    {
        "id": "P10",
        "claim": "multi-label-chain",
        "q": "For the Finance department, who is the department head and who sits under them two levels deep?",
    },
]


# Structured log events surfaced in the timeline. Anything else is dropped
# so the trace stays readable. Ordering here matches the natural lifecycle
# of a graph-search turn.
_TRACE_EVENTS: tuple[str, ...] = (
    "graph_max_hop_depth_invalid",
    "graph_schema_context_truncated",
    "graph_schema_chain_block_truncated",
    "graph_nl_to_cypher_generation_failed",
    "graph_nl_to_cypher_schema_validation",
    "graph_nl_to_cypher_candidate_rejected",
    "graph_search_hop_cap_exceeded",
    "graph_repair_candidate_flagged",
    "graph_nl_to_cypher_sufficiency",
    "graph_nl_to_cypher_repair_attempted",
    "graph_nl_to_cypher_repair_generation_failed",
    "graph_nl_to_cypher_entity_probe_hit",
    "graph_search_complete",
)


def _run_one(client: httpx.Client, probe: dict[str, str]) -> dict[str, Any]:
    corr = f"probe-{probe['id']}-{uuid.uuid4()}"
    payload: dict[str, Any] = {
        "query": probe["q"],
        "conversation_id": corr,
        "user_context": {
            "user_id": "probe-suite",
            "department": "emagine",
            "role": "user",
        },
        "tools": EMAGINE_TOOLS,
        "include_sources": True,
        "limit": 10,
    }
    t0 = time.perf_counter()
    try:
        r = client.post(
            f"{BASE}/api/internal/query",
            headers={"X-Correlation-ID": corr, "X-User-ID": "probe-suite"},
            json=payload,
            timeout=240.0,
        )
        latency = (time.perf_counter() - t0) * 1000
        data: dict[str, Any] | Any = (
            r.json() if r.status_code == 200 else {"status": r.status_code, "text": r.text}
        )
    except Exception as exc:  # pragma: no cover
        latency = (time.perf_counter() - t0) * 1000
        data = {"error": repr(exc)}

    meta = (data.get("metadata") if isinstance(data, dict) else {}) or {}
    sources = (data.get("sources") if isinstance(data, dict) else []) or []
    return {
        "id": probe["id"],
        "claim": probe["claim"],
        "question": probe["q"],
        "latency_ms": round(latency, 1),
        "tool_rounds": int(meta.get("tool_rounds") or 0),
        "sources_count": int(meta.get("source_count") or 0),
        "source_tools": sorted(
            {s.get("source") for s in sources if isinstance(s, dict) and s.get("source")}
        ),
        "confidence": meta.get("confidence"),
        "confidence_score": meta.get("confidence_score"),
        "grounding": meta.get("grounding"),
        "answer_preview": (data.get("answer") or "")[:260] if isinstance(data, dict) else None,
        "correlation_id": corr,
    }


def _collect_trace(container: str, correlation_id: str, since_ts: int) -> list[dict[str, Any]]:
    """Pull structured logs for ``correlation_id`` from the container.

    We shell out to ``docker logs`` instead of using the Docker SDK so
    the script has no extra dependencies beyond ``httpx``. Each stdout
    line is parsed as JSON; non-JSON lines are skipped.
    """
    try:
        out = subprocess.run(
            ["docker", "logs", "--since", str(since_ts), container],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        return [{"_error": repr(exc)}]

    events: list[dict[str, Any]] = []
    for line in out.stdout.splitlines():
        line = line.strip()
        if not line or line[0] != "{":
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if obj.get("correlation_id") != correlation_id:
            continue
        if obj.get("message") not in _TRACE_EVENTS:
            continue
        events.append(obj)
    events.sort(key=lambda e: e.get("timestamp", ""))
    return events


def _render_trace(events: list[dict[str, Any]]) -> str:
    """Condense a trace into a compact, human-readable timeline."""
    if not events:
        return "   (no graph_search events captured — query did not exercise the graph tool)"
    lines: list[str] = []
    step = 0
    for e in events:
        if "_error" in e:
            lines.append(f"   [trace-error] {e['_error']}")
            continue
        step += 1
        msg = e.get("message", "?")
        ts = (e.get("timestamp") or "")[-13:-1]
        prefix = f"   {step:>2}. {ts}  {msg}"

        if msg == "graph_schema_context_truncated":
            lines.append(f"{prefix}  dropped={e.get('dropped_chars')}  budget={e.get('budget')}")
        elif msg == "graph_schema_chain_block_truncated":
            lines.append(
                f"{prefix}  kept={e.get('kept')}  omitted={e.get('omitted')}  "
                f"budget={e.get('budget')}"
            )
        elif msg == "graph_nl_to_cypher_generation_failed":
            lines.append(f"{prefix}  error={(e.get('error') or '')[:140]}")
        elif msg == "graph_nl_to_cypher_schema_validation":
            lines.append(
                f"{prefix}  candidates={e.get('candidates')}  flagged={e.get('flagged')}  "
                f"ref_violations={e.get('reference_violations') or []}  "
                f"sample_violations={e.get('sample_violations') or []}"
            )
        elif msg == "graph_nl_to_cypher_candidate_rejected":
            lines.append(
                f"{prefix}  reason={e.get('reason')}  "
                f"candidate={(e.get('candidate') or '')[:140]}"
            )
        elif msg == "graph_search_hop_cap_exceeded":
            lines.append(
                f"{prefix}  cap={e.get('cap')}  "
                f"snippet={(e.get('cypher_snippet') or '')[:120]}"
            )
        elif msg == "graph_repair_candidate_flagged":
            lines.append(f"{prefix}  violations={e.get('violations') or []}")
        elif msg == "graph_nl_to_cypher_sufficiency":
            lines.append(
                f"{prefix}  result_count={e.get('result_count')}  "
                f"sufficiency={e.get('sufficiency')}  threshold={e.get('threshold')}  "
                f"initial={e.get('initial_candidates')}  fallback={e.get('fallback_candidates')}"
            )
        elif msg == "graph_nl_to_cypher_repair_attempted":
            lines.append(
                f"{prefix}  triggered_by={e.get('triggered_by')}  "
                f"repaired_rows={e.get('repaired_rows')}  errors={e.get('repaired_errors')}"
            )
        elif msg == "graph_nl_to_cypher_repair_generation_failed":
            lines.append(f"{prefix}  error={(e.get('error') or '')[:140]}")
        elif msg == "graph_nl_to_cypher_entity_probe_hit":
            lines.append(f"{prefix}  matches={e.get('matches')}")
        elif msg == "graph_search_complete":
            trunc_reason = e.get("truncation_reason")
            trunc_part = (
                f"truncated={e.get('truncated')}"
                if not trunc_reason
                else f"truncated={e.get('truncated')}({trunc_reason})"
            )
            lines.append(
                f"{prefix}  mode={e.get('mode')}  rows={e.get('rows')}  "
                f"hop_count_max={e.get('hop_count_max')}  "
                f"varlen={e.get('used_variable_length')}  "
                f"{trunc_part}  "
                f"repair_attempted={e.get('repair_attempted')}  "
                f"declared_chains={e.get('declared_chains') or []}"
            )
            cypher = (e.get("executed_cypher") or "").replace("\n", " ")[:220]
            if cypher:
                lines.append(f"        executed: {cypher}")
        else:
            lines.append(prefix)
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--container", default="retrieval-agent")
    parser.add_argument("--limit-probes", type=int, default=len(PROBES))
    parser.add_argument(
        "--only",
        default="",
        help="Comma-separated probe IDs (e.g. ``P4,P6,P8``); overrides --limit-probes.",
    )
    parser.add_argument("--out", type=Path, default=Path("/tmp/lra_probe_019.json"))
    args = parser.parse_args()

    if args.only:
        wanted = {p.strip() for p in args.only.split(",") if p.strip()}
        probes = [p for p in PROBES if p["id"] in wanted]
    else:
        probes = PROBES[: args.limit_probes]
    since_ts = int(time.time()) - 2  # 2 s of slack for the first log line
    results: list[dict[str, Any]] = []

    with httpx.Client() as client:
        for idx, probe in enumerate(probes, 1):
            print(f"\n[{idx}/{len(probes)}] {probe['id']} ({probe['claim']})  {probe['q']}")
            res = _run_one(client, probe)
            # Small delay so ``docker logs --since`` catches the last line.
            time.sleep(1.0)
            trace = _collect_trace(args.container, res["correlation_id"], since_ts)
            res["trace_event_count"] = len(trace)
            results.append(res)

            print(
                f"   summary: latency={res['latency_ms']/1000:.1f}s  "
                f"rounds={res['tool_rounds']}  "
                f"src={res['sources_count']} {res['source_tools']}  "
                f"conf={res['confidence']}  grd={res['grounding']}"
            )
            print(_render_trace(trace))
            print(f"   answer: {res['answer_preview']}")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(results, indent=2, default=str) + "\n", encoding="utf-8")
    print(f"\nWrote {args.out}")


if __name__ == "__main__":
    main()
