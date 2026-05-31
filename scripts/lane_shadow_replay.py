"""Offline shadow-mode replay for the tool-lane classifier (spec 020).

Compresses the 5-day shadow-mode observation window into a batch job.
For each finalize span in Phoenix over a configurable window:

  1. Extract the user query (from the LangGraph root span's
     ``attributes.input.value`` — that span carries the raw message;
     finalize itself doesn't).
  2. Extract the observed tool paradigms from the finalize span's
     ``attributes.output.value.execution_meta.search_queries[].tool``.
  3. Run the extended conversational_gate classifier on the user
     query (no live retrieval — just the structured LLM call).
  4. Record ``(predicted_lane, observed_lane)`` pair, compute drift
     and per-lane accuracy.

Output:
  - ``specs/020-tool-lane-selection/evidence/shadow_replay_<ts>.json``
    raw per-turn results for reviewer spot-check
  - ``specs/020-tool-lane-selection/evidence/shadow_replay_<ts>.md``
    human-readable summary with confusion matrix + sample misses

Run::

    kubectl port-forward service/phoenix 6006:6006 -n ignition-internal &
    CHECKPOINTER__BACKEND=memory uv run python \\
        scripts/lane_shadow_replay.py

Environment::

    OBSERVABILITY__ENDPOINT  Phoenix base URL (default localhost:6006)
    PHOENIX_PROJECT          default ``retrieval-agent``
    WINDOW_DAYS              default 14
    SAMPLE_LIMIT             cap total turns replayed (default 100)
    MODEL                    LiteLLM model for the classifier
                             (default ``vertex_ai/claude-haiku-4-5``)
    CONCURRENCY              parallel classifier calls (default 8)
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "src"))

from retrieval_agent.generation.llm import LLMGenerator  # noqa: E402
from retrieval_agent.graph.nodes.conversational_gate import (  # noqa: E402
    ConversationalGateResult,
    _apply_turn_intent_invariants,
    _resolve_gate_prompt,
)

PHOENIX_URL = os.environ.get("OBSERVABILITY__ENDPOINT", "http://localhost:6006")
PROJECT = os.environ.get("PHOENIX_PROJECT", "retrieval-agent")
WINDOW_DAYS = int(os.environ.get("WINDOW_DAYS", "14"))
SAMPLE_LIMIT = int(os.environ.get("SAMPLE_LIMIT", "100"))
MODEL = os.environ.get("MODEL", "vertex_ai/claude-haiku-4-5")
CONCURRENCY = int(os.environ.get("CONCURRENCY", "8"))

# Tool-name prefixes → paradigm. Matches the one used in scripts/
# run_pre_impl_gate.py so replay and gate share the same observed-lane
# derivation logic.
_INTERNAL_PREFIXES = ("emagine_", "personal_", "domain_")
_WEB_PREFIXES = ("perplexity_", "tavily_", "web_")
_UTILITY_TOOLS = {
    "analyze_and_plan",
    "mermaid_chart",
    "date_time",
    "currency_converter",
    "summarize",
    "think",
    "request_clarification",
}


def _paradigm_for(tool_id: str) -> str:
    if not tool_id:
        return ""
    if tool_id in _UTILITY_TOOLS:
        return "UTILITY"
    if tool_id.startswith(_INTERNAL_PREFIXES):
        return "INTERNAL_KB"
    if tool_id.startswith(_WEB_PREFIXES):
        return "WEB"
    return ""


def _derive_observed_lane(tool_names: list[str]) -> str:
    paradigms: set[str] = set()
    for name in tool_names:
        p = _paradigm_for(name)
        if p and p != "UTILITY":
            paradigms.add(p)
    if not paradigms:
        return "LLM_ONLY"
    if paradigms == {"INTERNAL_KB"}:
        return "INTERNAL"
    if paradigms == {"WEB"}:
        return "EXTERNAL"
    if paradigms == {"INTERNAL_KB", "WEB"}:
        return "HYBRID"
    return "UNDETERMINED"


# ── Phoenix data access ─────────────────────────────────────────────────────


def _paginated_pull(client: Any, filter_cond: str, window_days: int) -> Any | None:
    """Day-by-day pull to avoid server-side filtered-query timeouts."""
    import pandas as pd
    from phoenix.client.types.spans import SpanFilter, SpanQuery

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
        except Exception as exc:  # noqa: BLE001
            print(f"  day -{d + 1}: ERROR {type(exc).__name__}: {str(exc)[:60]}")
            continue
        if len(dfi):
            dfs.append(dfi)
    if not dfs:
        return None
    return pd.concat(dfs, ignore_index=True)


def _extract_turns(finalize_df: Any, langgraph_df: Any) -> list[dict[str, Any]]:
    """Join finalize spans with LangGraph root spans on trace_id.

    Finalize carries the execution_meta (paradigms observed); LangGraph
    root carries the raw user message. We keep the first observation per
    trace so multi-turn conversations don't duplicate.
    """
    # trace_id → raw user message
    user_q: dict[str, str] = {}
    if langgraph_df is not None and len(langgraph_df):
        for _, r in langgraph_df.iterrows():
            tid = r.get("context.trace_id", "")
            inp = r.get("attributes.input.value")
            if not isinstance(inp, str) or not tid or tid in user_q:
                continue
            try:
                parsed = json.loads(inp)
            except json.JSONDecodeError:
                continue
            if not isinstance(parsed, dict):
                continue
            q = parsed.get("query", "")
            if not q:
                for m in parsed.get("messages") or []:
                    if isinstance(m, dict) and m.get("type") == "human":
                        q = m.get("content", "")
                        break
            if q:
                user_q[tid] = q

    turns: list[dict[str, Any]] = []
    for _, r in finalize_df.iterrows():
        tid = r.get("context.trace_id", "")
        out_raw = r.get("attributes.output.value")
        if not isinstance(out_raw, str):
            continue
        try:
            out = json.loads(out_raw)
        except json.JSONDecodeError:
            continue
        em = (out or {}).get("execution_meta", {}) or {}
        sqs = em.get("search_queries", []) or []
        tool_names = [sq.get("tool", "") for sq in sqs if isinstance(sq, dict) and sq.get("tool")]
        query = user_q.get(tid, "")
        if not query:
            # Fallback: first tool's query is the agent's reformulated
            # search. Worse signal than the raw user message but better
            # than skipping the trace.
            query = sqs[0].get("query", "") if sqs and isinstance(sqs[0], dict) else ""
        if not query:
            continue

        observed = _derive_observed_lane(tool_names)
        turns.append(
            {
                "trace_id": tid,
                "query": query,
                "tool_sequence": tool_names,
                "observed_lane": observed,
                "confidence": em.get("confidence", ""),
                "grounding": em.get("grounding", ""),
                "intent_type": em.get("intent_type", ""),
                "start_time": str(r.get("start_time", "")),
            }
        )
    return turns


# ── Classifier invocation ───────────────────────────────────────────────────


@dataclass
class ReplayResult:
    trace_id: str
    query: str
    observed_lane: str
    predicted_lane: str
    lane_confidence: float
    internal_entity_evidence: list[str]
    external_signal_evidence: list[str]
    evidence_mismatch: bool
    confidence_below_floor: bool
    classifier_error: str = ""
    tool_sequence: list[str] = field(default_factory=list)
    turn_confidence: str = ""
    turn_grounding: str = ""


async def _classify_one(
    turn: dict[str, Any],
    generator: LLMGenerator,
    sem: asyncio.Semaphore,
) -> ReplayResult:
    prompt = (
        "Recent conversation:\n(no prior conversation)\n\n"
        f'Current user message: "{turn["query"]}"\n\n'
        "Classify this message. Populate BOTH `classification` "
        "(conversational | substantive) AND `lane` "
        "(one of the five lane labels)."
    )
    system_prompt = _resolve_gate_prompt("enforced")

    async with sem:
        try:
            from unittest.mock import MagicMock, patch

            cfg = MagicMock(
                turn_intent=MagicMock(
                    flag_state="enforced",
                    vocabulary_token_cap=80,
                    short_circuit_confidence_floor=0.7,
                )
            )
            with patch(
                "retrieval_agent.graph.nodes.conversational_gate.get_graph_config",
                return_value=cfg,
            ):
                result = await generator.generate_structured(
                    response_model=ConversationalGateResult,
                    prompt=prompt,
                    system_prompt=system_prompt,
                    temperature=0.0,
                    max_retries=1,
                    model=MODEL,
                )
                ti = _apply_turn_intent_invariants(result)
        except Exception as exc:  # noqa: BLE001
            return ReplayResult(
                trace_id=turn["trace_id"],
                query=turn["query"],
                observed_lane=turn["observed_lane"],
                predicted_lane="ERROR",
                lane_confidence=0.0,
                internal_entity_evidence=[],
                external_signal_evidence=[],
                evidence_mismatch=False,
                confidence_below_floor=False,
                classifier_error=str(exc)[:200],
                tool_sequence=turn["tool_sequence"],
                turn_confidence=turn.get("confidence", ""),
                turn_grounding=turn.get("grounding", ""),
            )

    return ReplayResult(
        trace_id=turn["trace_id"],
        query=turn["query"],
        observed_lane=turn["observed_lane"],
        predicted_lane=ti["lane"],
        lane_confidence=float(ti["lane_confidence"]),
        internal_entity_evidence=list(ti.get("internal_entity_evidence", []))[:6],
        external_signal_evidence=list(ti.get("external_signal_evidence", []))[:6],
        evidence_mismatch=bool(ti.get("evidence_mismatch", False)),
        confidence_below_floor=bool(ti.get("confidence_below_floor", False)),
        tool_sequence=turn["tool_sequence"],
        turn_confidence=turn.get("confidence", ""),
        turn_grounding=turn.get("grounding", ""),
    )


# ── Reporting ──────────────────────────────────────────────────────────────


def _render_report(results: list[ReplayResult], out_dir: Path, ts: str) -> Path:
    total = len(results)
    errors = [r for r in results if r.classifier_error]
    ok = [r for r in results if not r.classifier_error]
    matches = [r for r in ok if r.predicted_lane == r.observed_lane]
    accuracy = (len(matches) / len(ok)) if ok else 0.0

    # Per-lane (observed) accuracy
    per_observed: dict[str, tuple[int, int]] = {}
    for r in ok:
        cur = per_observed.get(r.observed_lane, (0, 0))
        per_observed[r.observed_lane] = (
            cur[0] + (1 if r.predicted_lane == r.observed_lane else 0),
            cur[1] + 1,
        )

    # Full confusion matrix (predicted x observed)
    confusion: dict[tuple[str, str], int] = Counter()
    for r in ok:
        confusion[(r.predicted_lane, r.observed_lane)] += 1

    predicted_labels = sorted({k[0] for k in confusion})
    observed_labels = sorted({k[1] for k in confusion})

    lines = [
        f"# Lane Shadow-Replay Results ({ts})",
        "",
        "**Spec**: [020 tool-lane selection](../spec.md)",
        f"**Source**: Phoenix `{PROJECT}` — last {WINDOW_DAYS} days",
        f"**Classifier model**: `{MODEL}`",
        f"**Turns replayed**: {total} ({len(errors)} errors, {len(ok)} scored)",
        "",
        "Offline compression of the shadow-mode observation window. For each",
        "finalize span pulled from Phoenix we extract the raw user query,",
        "run the extended gate classifier on it, derive the observed lane",
        "from the paradigms actually called in the trace, and score",
        "predicted vs observed. Replaces the ≥5-day shadow-traffic wait",
        "with a batch job.",
        "",
        "## Headline numbers",
        "",
        f"- **Overall lane match**: {len(matches)}/{len(ok)} = **{accuracy:.1%}**",
        f"- **Classifier errors**: {len(errors)} ({len(errors) / total * 100:.1f}% of replayed)",
        "",
        "### Per-observed-lane accuracy",
        "",
        "| Observed lane | Matches | Total | Accuracy |",
        "|---|---|---|---|",
    ]
    for lane in sorted(per_observed):
        m, t = per_observed[lane]
        lines.append(f"| {lane} | {m} | {t} | {(m / t):.1%} |")

    lines += [
        "",
        "### Confusion matrix (rows=predicted, cols=observed)",
        "",
        "| predicted \\ observed | " + " | ".join(observed_labels) + " |",
        "|---" + "|---" * len(observed_labels) + "|",
    ]
    for p in predicted_labels:
        row = [str(confusion.get((p, o), 0)) for o in observed_labels]
        lines.append(f"| {p} | " + " | ".join(row) + " |")

    # Interpretation note on the honest caveats
    lines += [
        "",
        "## Interpretation",
        "",
        "**The observed-lane signal is derived from agent behaviour, not user",
        "intent.** If the agent was wrong in production (e.g. over-retrieved",
        "with `perplexity_search` on an internal query), we record that as",
        "`HYBRID` even though the true lane is `INTERNAL`. Classifier",
        "predictions that differ from observed on these traces may be MORE",
        "correct than the agent was, not less — per-row drift isn't",
        "automatically a classifier error.",
        "",
        "The T052 gate-run on this same Phoenix instance flagged ~8% clean",
        "wrong-lane on the agent's side (realistically 15-30% accounting for",
        "DEV developer-test bias). A similar fraction of the drift below is",
        "expected to be the classifier correctly disagreeing with the agent.",
        "",
        "**Use this table to**:",
        "- Confirm clean-lane accuracy is high (low-risk path)",
        "- Spot-check the HYBRID column — did the classifier predict HYBRID",
        "  on turns the agent handled as single-paradigm? Those are the",
        "  cases the guided/enforced rollout would shift",
        "- Look for systematic mis-prediction on one predicted lane",
        "",
    ]

    # Sample misses — first 5 per (predicted, observed) pair that differs
    lines += ["## Sample misses (predicted ≠ observed)", ""]
    mismatch_samples: dict[tuple[str, str], list[ReplayResult]] = {}
    for r in ok:
        if r.predicted_lane == r.observed_lane:
            continue
        key = (r.predicted_lane, r.observed_lane)
        mismatch_samples.setdefault(key, []).append(r)

    for (pred, obs), samples in sorted(mismatch_samples.items()):
        lines.append(f"### predicted={pred}, observed={obs} ({len(samples)} cases)")
        for s in samples[:5]:
            q = s.query.replace("\n", " ")[:140]
            tools = ",".join(s.tool_sequence[:5])
            lines.append(f"- `{q}`")
            lines.append(
                f"  - tools={tools} internal_ev={s.internal_entity_evidence} "
                f"external_ev={s.external_signal_evidence} conf={s.lane_confidence:.2f}"
            )
        lines.append("")

    md_path = out_dir / f"shadow_replay_{ts}.md"
    md_path.write_text("\n".join(lines))
    return md_path


async def main() -> int:
    from phoenix.client import Client

    out_dir = _ROOT / "specs" / "020-tool-lane-selection" / "evidence"
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")

    client = Client(base_url=PHOENIX_URL.rstrip("/").split("/v1/")[0])
    client._client.timeout = httpx.Timeout(60.0)

    print(f"Pulling finalize spans from {PROJECT} (last {WINDOW_DAYS}d) ...")
    finalize_df = _paginated_pull(client, "name == 'finalize'", WINDOW_DAYS)
    if finalize_df is None or len(finalize_df) == 0:
        print("no finalize spans returned; aborting")
        return 1
    print(f"  {len(finalize_df)} finalize spans")

    print("Pulling LangGraph root spans (for user queries) ...")
    lg_df = _paginated_pull(client, "name == 'LangGraph'", WINDOW_DAYS)
    print(f"  {0 if lg_df is None else len(lg_df)} LangGraph spans")

    turns = _extract_turns(finalize_df, lg_df)
    print(f"  parsed {len(turns)} turns with resolvable user queries")
    turns = turns[:SAMPLE_LIMIT]
    print(f"  classifying {len(turns)} turns against {MODEL} ...")

    # Dump raw turns as evidence pre-classifier (reviewer spot-check)
    raw_path = out_dir / f"shadow_replay_{ts}_turns.json"
    raw_path.write_text(json.dumps(turns, indent=2))

    generator = LLMGenerator()
    sem = asyncio.Semaphore(CONCURRENCY)
    t0 = time.monotonic()
    results = await asyncio.gather(*(_classify_one(t, generator, sem) for t in turns))
    elapsed = time.monotonic() - t0
    print(f"  classified in {elapsed:.1f}s ({elapsed / len(results):.2f}s/turn avg)")

    # Persist raw results + markdown summary
    results_path = out_dir / f"shadow_replay_{ts}.json"
    results_path.write_text(
        json.dumps(
            [
                {
                    **r.__dict__,
                    "tool_sequence": list(r.tool_sequence),
                    "internal_entity_evidence": list(r.internal_entity_evidence),
                    "external_signal_evidence": list(r.external_signal_evidence),
                }
                for r in results
            ],
            indent=2,
        )
    )
    md_path = _render_report(results, out_dir, ts)
    print(f"\nWrote:\n  {results_path}\n  {md_path}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
