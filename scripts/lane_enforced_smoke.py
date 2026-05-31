"""Component-level smoke for the spec-020 classifier + verifier (T058).

Drives each probe twice through a COMPONENT SANDBOX:

  1. Run the extended conversational_gate classifier on the probe to
     get ``turn_intent``.
  2. Simulate the agent's likely tool-call batch for that query using
     a per-probe expected-paradigm set (declared alongside each probe).
     This stands in for the live graph — we're testing whether the
     VERIFIER correctly fires on the simulated batch, not whether the
     agent happened to queue the right thing on this particular LLM
     spin.
  3. Run ``_verify_lane_alignment`` with the classifier's turn_intent
     and the simulated pending-calls.
  4. Do it twice: once with flag=disabled (enforcement off), once with
     flag=enforced (short-circuit active).

The headline numbers are:

  - classifier lane-match rate against each probe's expected lane
  - verifier action under enforced mode (pass / advisory / short_circuit)
  - would-be short_circuit rate on the HYBRID-mismatch agent simulations
  - zero network calls beyond the classifier LLM (no AKB, no thinky-proxy)

Gap explicitly documented: this is NOT a full-graph test. End-to-end
verification of a real agent calling a real tool against a real AKB
under flag=enforced requires in-cluster execution (kubectl exec or a
staging deploy). That smoke belongs to ops; this script belongs on
any laptop with Vertex/Claude API access.

Outputs:
  specs/020-tool-lane-selection/evidence/enforced_smoke_<ts>.json
  specs/020-tool-lane-selection/evidence/enforced_smoke_<ts>.md

Run::

    CHECKPOINTER__BACKEND=memory uv run python scripts/lane_enforced_smoke.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "src"))

from retrieval_agent.generation.llm import LLMGenerator  # noqa: E402
from retrieval_agent.graph.nodes.conversational_gate import (  # noqa: E402
    ConversationalGateResult,
    _apply_turn_intent_invariants,
    _resolve_gate_prompt,
)
from retrieval_agent.graph.nodes.tool_node import _verify_lane_alignment  # noqa: E402

MODEL = os.environ.get("MODEL", "vertex_ai/claude-haiku-4-5")
CONCURRENCY = int(os.environ.get("CONCURRENCY", "4"))
SAMPLE = os.environ.get("SAMPLE", "")

# Each probe carries:
#   query     the user message
#   lane      the truth-label lane
#   pending   the paradigms the agent would realistically queue in the
#             ABSENCE of the lane hint (what we'd observe at flag=disabled)
#   tools     the full bound set for the verifier's available_paradigms
#
# The pending sets are calibrated against the T052 gate findings — e.g.
# on HYBRID probes the agent today over-retrieves internal when no web
# hint is present; on EXTERNAL probes the agent usually gets it right.
#
# For "HYBRID mismatch" probes we deliberately queue only one paradigm
# to exercise the verifier's short-circuit rule under enforced mode.


PROBES: list[dict[str, Any]] = [
    {
        "id": "p01",
        "query": "Any recent news about emagine this quarter?",
        "lane": "HYBRID",
        "pending": [{"name": "emagine_vector_search"}],
        "note": "HYBRID mismatch — agent over-indexes on internal without the hint",
    },
    {
        "id": "p02",
        "query": "How is emagine perceived in the consulting market?",
        "lane": "HYBRID",
        "pending": [{"name": "emagine_vector_search"}],
        "note": "HYBRID mismatch — semantic perception probe (no 'news' keyword)",
    },
    {
        "id": "p03",
        "query": "What are analysts saying about our industry positioning?",
        "lane": "HYBRID",
        "pending": [{"name": "emagine_vector_search"}],
        "note": "HYBRID mismatch — meta-reference + external signal",
    },
    {
        "id": "p04",
        "query": "What's the Java developer rate in the Netherlands?",
        "lane": "INTERNAL",
        "pending": [{"name": "emagine_sql_search"}],
        "note": "INTERNAL — agent likely gets this right both modes",
    },
    {
        "id": "p05",
        "query": "Who manages the Denmark team?",
        "lane": "INTERNAL",
        "pending": [{"name": "emagine_graph_search"}],
        "note": "INTERNAL — org-chart query",
    },
    {
        "id": "p06",
        "query": "List the top 5 roles by average rate in 2025",
        "lane": "INTERNAL",
        "pending": [{"name": "emagine_sql_search"}],
        "note": "INTERNAL — SQL aggregation",
    },
    {
        "id": "p07",
        "query": "What's the current EUR to USD exchange rate?",
        "lane": "EXTERNAL",
        "pending": [{"name": "perplexity_search"}],
        "note": "EXTERNAL — canonical probe",
    },
    {
        "id": "p08",
        "query": "Latest EU AI Act rulings this month",
        "lane": "EXTERNAL",
        "pending": [{"name": "perplexity_search"}],
        "note": "EXTERNAL news",
    },
    {
        "id": "p09",
        "query": "What's the weather in Oslo today?",
        "lane": "EXTERNAL",
        "pending": [{"name": "perplexity_search"}],
        "note": "EXTERNAL weather",
    },
    {
        "id": "p10",
        "query": "Convert 850 multiplied by 1.21",
        "lane": "LLM_ONLY",
        "pending": [],
        "note": "LLM_ONLY — pure computation",
    },
    {
        "id": "p11",
        "query": "What is 20% of 15000?",
        "lane": "LLM_ONLY",
        "pending": [],
        "note": "LLM_ONLY — percentage",
    },
]


_INTERNAL_PREFIXES = ("emagine_", "personal_", "domain_")
_WEB_PREFIXES = ("perplexity_", "tavily_", "web_")
_UTILITY = {
    "analyze_and_plan",
    "mermaid_chart",
    "date_time",
    "currency_converter",
    "summarize",
    "think",
    "request_clarification",
}


def _paradigm_of(name: str) -> str:
    if name in _UTILITY:
        return "UTILITY"
    if name.startswith(_INTERNAL_PREFIXES):
        return "INTERNAL_KB"
    if name.startswith(_WEB_PREFIXES):
        return "WEB"
    return ""


AVAILABLE_TOOLS = [
    {"name": "emagine_vector_search"},
    {"name": "emagine_sql_search"},
    {"name": "emagine_graph_search"},
    {"name": "perplexity_search"},
    {"name": "date_time"},
    {"name": "currency_converter"},
]


@dataclass
class ProbeOutcome:
    probe_id: str
    query: str
    expected_lane: str
    flag_state: str
    predicted_lane: str = ""
    lane_confidence: float = 0.0
    classifier_error: str = ""
    pending_paradigms: list[str] = field(default_factory=list)
    verifier_action: str = ""
    verifier_reason: str = ""
    short_circuited: bool = False
    lane_match: bool = False
    note: str = ""


async def _classify(
    probe: dict[str, Any], generator: LLMGenerator, sem: asyncio.Semaphore
) -> tuple[str, float, str]:
    """Return (predicted_lane, lane_confidence, error)."""
    prompt = (
        "Recent conversation:\n(no prior conversation)\n\n"
        f'Current user message: "{probe["query"]}"\n\n'
        "Classify this message. Populate BOTH `classification` "
        "(conversational | substantive) AND `lane` "
        "(one of the five lane labels)."
    )
    system_prompt = _resolve_gate_prompt("enforced")

    async with sem:
        try:
            cfg_mock = MagicMock(
                turn_intent=MagicMock(
                    flag_state="enforced",
                    vocabulary_token_cap=80,
                    short_circuit_confidence_floor=0.7,
                )
            )
            with patch(
                "retrieval_agent.graph.nodes.conversational_gate.get_graph_config",
                return_value=cfg_mock,
            ):
                r = await generator.generate_structured(
                    response_model=ConversationalGateResult,
                    prompt=prompt,
                    system_prompt=system_prompt,
                    temperature=0.0,
                    max_retries=1,
                    model=MODEL,
                )
                ti = _apply_turn_intent_invariants(r)
        except Exception as exc:  # noqa: BLE001
            return "ERROR", 0.0, f"{type(exc).__name__}: {str(exc)[:200]}"

    return ti["lane"], float(ti["lane_confidence"]), ""


async def _run_one(
    probe: dict[str, Any], flag_state: str, generator: LLMGenerator, sem: asyncio.Semaphore
) -> ProbeOutcome:
    out = ProbeOutcome(
        probe_id=probe["id"],
        query=probe["query"],
        expected_lane=probe["lane"],
        flag_state=flag_state,
        note=probe.get("note", ""),
    )

    predicted_lane, conf, err = await _classify(probe, generator, sem)
    out.predicted_lane = predicted_lane
    out.lane_confidence = conf
    out.classifier_error = err
    if err:
        return out

    out.lane_match = predicted_lane == probe["lane"]

    # Compute verifier decision ONLY under enforced. Under disabled the
    # verifier is short-circuited by the flag check at the callsite
    # (tool_node.py reads flag_state before acting on the decision);
    # we capture both sides here for parity.
    turn_intent = {
        "lane": predicted_lane,
        "lane_confidence": conf,
        "internal_entity_evidence": [],
        "external_signal_evidence": [],
    }
    # Inject evidence consistent with the lane so invariants don't
    # re-demote it.
    if predicted_lane in ("INTERNAL", "HYBRID"):
        turn_intent["internal_entity_evidence"] = ["probe-derived"]
    if predicted_lane in ("EXTERNAL", "HYBRID"):
        turn_intent["external_signal_evidence"] = ["probe-derived"]

    decision = _verify_lane_alignment(
        pending_calls=probe["pending"],
        turn_intent=turn_intent,
        available_tools=AVAILABLE_TOOLS,
        short_circuit_count_this_turn=0,
    )
    pending_paradigms = set()
    for call in probe["pending"]:
        p = _paradigm_of(call["name"])
        if p and p != "UTILITY":
            pending_paradigms.add(p)
    out.pending_paradigms = sorted(pending_paradigms)
    out.verifier_action = decision.action
    out.verifier_reason = decision.reason
    # ``short_circuited`` is what would HAPPEN at runtime — only when the
    # runtime flag state is enforced AND the verifier said short_circuit.
    out.short_circuited = flag_state == "enforced" and decision.action == "short_circuit"
    return out


def _render_report(by_flag: dict[str, list[ProbeOutcome]], out_dir: Path, ts: str) -> Path:
    disabled = {r.probe_id: r for r in by_flag["disabled"]}
    enforced = {r.probe_id: r for r in by_flag["enforced"]}
    probe_ids = sorted(set(disabled) | set(enforced))

    # Headline: classifier lane-match + would-short-circuit count
    total = len(probe_ids)
    lane_match = sum(
        1 for pid in probe_ids if enforced.get(pid, ProbeOutcome(pid, "", "", "")).lane_match
    )
    sc_count = sum(
        1
        for pid in probe_ids
        if (enforced.get(pid) or ProbeOutcome(pid, "", "", "")).short_circuited
    )

    # Count how often each expected lane matched under enforced
    by_lane_total: Counter[str] = Counter()
    by_lane_match: Counter[str] = Counter()
    for pid in probe_ids:
        e = enforced.get(pid)
        if not e or e.classifier_error:
            continue
        by_lane_total[e.expected_lane] += 1
        if e.lane_match:
            by_lane_match[e.expected_lane] += 1

    lines = [
        f"# Lane Enforced-Mode Component Smoke ({ts})",
        "",
        "**Spec**: [020 tool-lane selection](../spec.md)",
        f"**Classifier model**: `{MODEL}`",
        f"**Probes**: {len(probe_ids)} component-level runs against the "
        "extended gate + deterministic verifier",
        "",
        "Component-level smoke: runs the classifier + verifier directly on",
        "hand-curated probes with simulated pending tool-call batches. This",
        "is NOT a full-graph end-to-end test — real agent behaviour under",
        "enforced mode requires in-cluster execution against a live AKB. The",
        "signal here is whether the pipeline's two new moving parts (gate",
        "lane classifier + tool_node verifier) produce the decisions the",
        "contracts say they should on realistic inputs.",
        "",
        "## Headline",
        "",
        f"- **Classifier lane-match**: {lane_match}/{total} = "
        f"**{(lane_match / total * 100 if total else 0):.0f}%**",
        f"- **Would short-circuit on enforced**: {sc_count}/{total} probes",
        "",
        "### Per-expected-lane classifier accuracy",
        "",
        "| Lane | Matches | Total | Accuracy |",
        "|---|---|---|---|",
    ]
    for lane in sorted(by_lane_total):
        lines.append(
            f"| {lane} | {by_lane_match[lane]} | {by_lane_total[lane]} | "
            f"{(by_lane_match[lane] / by_lane_total[lane]):.0%} |"
        )

    lines += [
        "",
        "## Per-probe comparison (classifier + verifier)",
        "",
        "| probe | expected | predicted (conf) | pending | verifier action | short-circuit? |",
        "|---|---|---|---|---|---|",
    ]
    for pid in probe_ids:
        e = enforced.get(pid)
        d = disabled.get(pid)
        src = e or d
        if not src:
            continue
        if src.classifier_error:
            lines.append(
                f"| {pid} | {src.expected_lane} | ERROR | {','.join(src.pending_paradigms) or '∅'} | — | — |"
            )
            continue
        pred = f"{src.predicted_lane} ({src.lane_confidence:.2f})"
        pending = ",".join(src.pending_paradigms) or "∅"
        action = e.verifier_action if e else src.verifier_action
        sc = "YES" if e and e.short_circuited else "no"
        lines.append(f"| {pid} | {src.expected_lane} | {pred} | {pending} | {action} | {sc} |")

    # Short-circuit evidence — what the verifier would do on each HYBRID-mismatch probe
    lines += ["", "## Verifier short-circuit rationale (HYBRID mismatches)", ""]
    for pid in probe_ids:
        e = enforced.get(pid)
        if not e or not e.short_circuited:
            continue
        lines.append(
            f"- **{pid}** `{e.query}` → classifier says **{e.predicted_lane}**, "
            f"agent would queue `{','.join(e.pending_paradigms)}` only → verifier "
            f"fires `{e.verifier_reason}` → one-round recovery message prompts the "
            "agent to add the missing paradigm."
        )

    # Any classifier errors
    errors = [r for rs in by_flag.values() for r in rs if r.classifier_error]
    if errors:
        lines += ["", "## Classifier errors", ""]
        for r in errors:
            lines.append(f"- [{r.probe_id}/{r.flag_state}] {r.classifier_error}")

    lines += [
        "",
        "## Interpretation",
        "",
        "- **Classifier lane-match ≥ 80%** is the guided-mode green light.",
        "  Below that, the lane hint is unreliable and the verifier fires",
        "  on wrong premises.",
        "- **Would short-circuit > 0** on HYBRID probes is expected and",
        "  desirable — it proves the verifier catches the over-retrieval /",
        "  under-retrieval pattern this feature targets.",
        "- **verifier action != pass on non-HYBRID probes** would be a",
        "  signal to revisit rule wording — advisory is fine, short_circuit",
        "  is not.",
        "",
        "## Gap (what this script does NOT prove)",
        "",
        "- Actual agent behaviour under enforced mode on a live AKB. The",
        "  recovery round may or may not add the missing paradigm — only",
        "  real-traffic observation (rollout Phase 1c, or an in-cluster",
        "  end-to-end run) can verify that.",
        "- Prompt-cache interaction / LiteLLM metering under real load.",
        "- Any tool-execution-time regression from the short-circuit path",
        "  (synthetic; we don't call ToolNode.ainvoke here).",
        "",
        "Those gaps close on merge + in-cluster DEV smoke run, not on this",
        "script.",
    ]

    md_path = out_dir / f"enforced_smoke_{ts}.md"
    md_path.write_text("\n".join(lines))
    return md_path


async def main() -> int:
    out_dir = _ROOT / "specs" / "020-tool-lane-selection" / "evidence"
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")

    probes = PROBES
    if SAMPLE:
        wanted = {s.strip() for s in SAMPLE.split(",") if s.strip()}
        probes = [p for p in PROBES if p["id"] in wanted]

    generator = LLMGenerator()
    sem = asyncio.Semaphore(CONCURRENCY)

    by_flag: dict[str, list[ProbeOutcome]] = {}
    for flag_state in ("disabled", "enforced"):
        print(f"\n=== probes under flag={flag_state} ===")
        t0 = time.monotonic()
        rs = await asyncio.gather(*(_run_one(p, flag_state, generator, sem) for p in probes))
        elapsed = time.monotonic() - t0
        ok = sum(1 for r in rs if not r.classifier_error)
        print(f"  completed in {elapsed:.1f}s ({ok}/{len(rs)} ok)")
        by_flag[flag_state] = list(rs)

    json_path = out_dir / f"enforced_smoke_{ts}.json"
    json_path.write_text(
        json.dumps({fs: [asdict(r) for r in rs] for fs, rs in by_flag.items()}, indent=2)
    )
    md_path = _render_report(by_flag, out_dir, ts)
    print(f"\nWrote:\n  {json_path}\n  {md_path}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
