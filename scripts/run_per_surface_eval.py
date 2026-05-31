"""Per-surface LLM evaluation runner for the post-017 lean architecture.

Replaces the pre-017 ``scripts/run_per_node_eval.py`` (removed in commit
6c3db78). The shape is deliberately the same:

* Layer 1 — structural pass/fail + latency per case.
* Layer 2 — LLM-as-judge rubric scoring per case (loaded from
  ``tests/golden/rubrics.yaml``).
* Cartesian sweep over ``surfaces × models × reasoning-effort levels``.

What changed is which surfaces are evaluated. The lean graph has
**five LLM-driven decision points** left; the old runner's five nodes
(``gate`` / ``planner`` / ``reflect`` / ``verify`` / ``finalize``) no
longer map 1:1.  The surfaces we score here are:

1. ``conversational_gate``   — classifier ``GATE_SYSTEM_PROMPT`` →
   ``ConversationalGateResult``.  Separate LLM call.
2. ``agent_tool_decision``   — main agent LLM deciding tool vs direct,
   which tools, and when to call ``request_clarification`` /
   ``analyze_and_plan``.  Separate LLM call (the primary agent call).
3. ``finalize_self_report``  — the agent's ``<agent_metadata>``
   envelope.  NOT a separate LLM call — rides on the agent's final
   no-tool-call turn — so we *harvest* it from the agent result
   instead of making a fresh call, and rubric-score the envelope that
   was emitted.
4. ``judge_grounding``       — separate parallel judge LLM
   (``JudgeVerdict``).  Fed a hermetic golden dataset of
   ``{question, answer, tool_trace}`` triples.
5. ``analyze_and_plan``      — also not a separate LLM call: the
   agent's choice to invoke the tool and the analysis string it
   passes.  Harvested from the agent result and rubric-scored.

Usage::

    # Full matrix (default: all surfaces x all efforts, concurrency 120),
    # mirroring the pre-017 node eval.
    CHECKPOINTER__BACKEND=memory uv run --env-file .env \\
        python scripts/run_per_surface_eval.py \\
        --surface all \\
        --models "vertex_ai/claude-haiku-4-5,vertex_ai/claude-sonnet-4-6,vertex_ai/gemini-2.5-flash"

    # Narrow sweep
    CHECKPOINTER__BACKEND=memory uv run --env-file .env \\
        python scripts/run_per_surface_eval.py \\
        --surface all \\
        --models vertex_ai/gemini-2.5-flash \\
        --reasoning-effort medium

    # Skip rubric for faster iteration (Layer 1 only)
    CHECKPOINTER__BACKEND=memory uv run --env-file .env \\
        python scripts/run_per_surface_eval.py \\
        --surface conversational_gate \\
        --models vertex_ai/gemini-2.5-flash --skip-rubric

See ``specs/017-lean-agent-architecture/baseline/024_eval_matrix_port.md``
for the full rationale behind the surface choice.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import time
import warnings
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "src"))

warnings.filterwarnings("ignore", category=UserWarning)
logging.getLogger("google").setLevel(logging.ERROR)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("litellm").setLevel(logging.WARNING)
logging.getLogger("LiteLLM").setLevel(logging.WARNING)
os.environ.setdefault("LITELLM_LOG", "ERROR")

import structlog  # noqa: E402

structlog.configure(
    wrapper_class=structlog.make_filtering_bound_logger(logging.WARNING),
)

from retrieval_agent.generation.llm import LLMGenerator  # noqa: E402

DATASET_DIR = _ROOT / "tests" / "golden" / "datasets"
RUBRICS_PATH = _ROOT / "tests" / "golden" / "rubrics.yaml"
DEFAULT_RESULTS_DIR = _ROOT / "tests" / "golden" / "results"

# Dataset file per surface. For harvest-mode surfaces (finalize_self_report,
# analyze_and_plan) we re-use the agent_tool_decision dataset: the agent's
# own output on those cases is what we rubric-score.
SURFACE_DATASETS: dict[str, list[str]] = {
    "conversational_gate": ["gate_golden.yaml"],
    "agent_tool_decision": ["conversational_grounding.yaml", "diverse_query_coverage.yaml"],
    "finalize_self_report": ["conversational_grounding.yaml", "diverse_query_coverage.yaml"],
    "judge_grounding": ["judge_golden.yaml"],
    "analyze_and_plan": ["conversational_grounding.yaml", "diverse_query_coverage.yaml"],
    # Spec 020: stubbed in Phase 1; full runner lands in T049. Dataset is
    # the Phase-1 skeleton (``items: []``) so the cartesian product yields
    # zero cases and ``--surface tool_lane`` is a safe no-op.
    "tool_lane": ["tool_lane.yaml"],
}

SUPPORTED_SURFACES: tuple[str, ...] = tuple(SURFACE_DATASETS)


# ── Rubric Pydantic models ──────────────────────────────────────────────────


class CriterionScore(BaseModel):
    """One criterion's rubric verdict."""

    criterion: str = Field(description="Name of the criterion being scored.")
    score: int = Field(ge=1, le=5, description="Score from 1 (worst) to 5 (best).")
    explanation: str = Field(description="Brief justification for the score.")


class RubricScore(BaseModel):
    """Overall rubric verdict for one case."""

    criteria_scores: list[CriterionScore] = Field(description="One entry per rubric criterion.")
    overall_score: int = Field(ge=1, le=5, description="Overall quality score 1-5.")
    overall_reasoning: str = Field(description="Summary reasoning for the overall score.")


# ── Data structures ─────────────────────────────────────────────────────────


@dataclass
class CaseResult:
    """Single-case outcome: structural pass/fail + rubric layer."""

    case_id: str
    model: str
    surface: str
    latency_ms: float
    passed: bool
    expected: dict[str, Any]
    actual: dict[str, Any]
    error: str = ""
    rubric_scores: dict[str, int] = field(default_factory=dict)
    rubric_explanations: dict[str, str] = field(default_factory=dict)
    rubric_overall: int = 0


@dataclass
class SurfaceSummary:
    """Aggregate stats for one (surface, effort, model) combo."""

    surface: str
    model: str
    effort: str = ""
    total_cases: int = 0
    passed: int = 0
    failed: int = 0
    errors: int = 0
    avg_latency_ms: float = 0.0
    p50_latency_ms: float = 0.0
    p95_latency_ms: float = 0.0
    min_latency_ms: float = 0.0
    max_latency_ms: float = 0.0
    latencies: list[float] = field(default_factory=list)
    avg_rubric_overall: float = 0.0
    avg_rubric_criteria: dict[str, float] = field(default_factory=dict)


# ── Rubric loading + scoring ────────────────────────────────────────────────


def _load_rubrics() -> dict[str, dict]:
    if not RUBRICS_PATH.exists():
        return {}
    with open(RUBRICS_PATH) as f:
        return yaml.safe_load(f) or {}


def _load_dataset(surface: str) -> list[dict]:
    """Load + merge the YAML dataset(s) for a surface.

    For ``agent_tool_decision`` / ``finalize_self_report`` /
    ``analyze_and_plan`` we union multiple YAMLs so the agent sweep sees
    a single combined case list. Every case is tagged with its source
    filename so raw-result readers can filter back if needed.
    """
    files = SURFACE_DATASETS[surface]
    merged: list[dict] = []
    for name in files:
        path = DATASET_DIR / name
        if not path.exists():
            continue
        raw = yaml.safe_load(path.read_text()) or {}
        for case in raw.get("cases", []) or []:
            case = dict(case)
            case.setdefault("_source", name)
            merged.append(case)
    return merged


async def _score_with_rubric(
    surface: str,
    case: dict,
    result: CaseResult,
    rubrics: dict[str, dict],
    judge_model: str,
    generator: LLMGenerator,
) -> None:
    """Score a single case result using LLM-as-judge rubric evaluation."""
    surface_rubric = rubrics.get(surface)
    if not surface_rubric or result.error:
        return

    criteria = surface_rubric.get("criteria", {})
    rating_rubric = surface_rubric.get("rating_rubric", {})

    criteria_text = "\n".join(f"  - {k}: {v}" for k, v in criteria.items())
    rubric_text = "\n".join(f"  {k}: {v}" for k, v in rating_rubric.items())

    case_context = json.dumps(
        {k: v for k, v in case.items() if k != "id" and not k.startswith("expected")},
        default=str,
    )[:3000]

    prompt = (
        f"Evaluate this LLM response for the `{surface}` surface.\n\n"
        f"=== INPUT ===\n{case_context}\n\n"
        f"=== MODEL OUTPUT ===\n{json.dumps(result.actual, default=str)[:3000]}\n\n"
        f"=== EXPECTED ===\n{json.dumps(result.expected, default=str)[:1000]}\n\n"
        f"=== STRUCTURAL PASS/FAIL ===\n{'PASSED' if result.passed else 'FAILED'}\n\n"
        "Score the response on each criterion below (1-5).\n\n"
        f"Criteria:\n{criteria_text}\n\n"
        f"Rating scale:\n{rubric_text}\n"
    )

    try:
        rubric_result = await generator.generate_structured(
            response_model=RubricScore,
            prompt=prompt,
            system_prompt=(
                "You are a strict evaluation judge. Score each criterion "
                "independently. A response can pass the structural check "
                "but still score low on quality criteria."
            ),
            temperature=0.0,
            max_retries=1,
            model=judge_model,
        )
        for cs in rubric_result.criteria_scores:
            result.rubric_scores[cs.criterion] = cs.score
            result.rubric_explanations[cs.criterion] = cs.explanation
        result.rubric_overall = rubric_result.overall_score
    except Exception:  # noqa: BLE001 — rubric failure never aborts the run
        pass


# ── Surface evaluators ──────────────────────────────────────────────────────


async def _eval_conversational_gate(
    case: dict, model: str, reasoning_effort: str, generator: LLMGenerator
) -> CaseResult:
    """Evaluate the gate classifier exactly as conversational_gate_node runs it."""
    from retrieval_agent.graph.nodes.conversational_gate import (
        GATE_SYSTEM_PROMPT,
        ConversationalGateResult,
    )

    history_lines: list[str] = []
    for turn in case.get("history", []):
        role = str(turn.get("role", "user")).capitalize()
        text = str(turn.get("text") or turn.get("content") or "")[:200]
        if text:
            history_lines.append(f"{role}: {text}")
    history_context = "\n".join(history_lines) if history_lines else "(no prior conversation)"

    message = case.get("message") or case.get("query") or ""
    prompt = (
        f"Recent conversation:\n{history_context}\n\n"
        f'Current user message: "{message}"\n\n'
        "Classify this message."
    )

    kwargs: dict[str, Any] = {}
    if reasoning_effort:
        kwargs["reasoning_effort"] = reasoning_effort

    start = time.monotonic()
    try:
        result = await generator.generate_structured(
            response_model=ConversationalGateResult,
            prompt=prompt,
            system_prompt=GATE_SYSTEM_PROMPT,
            temperature=0.0,
            max_retries=1,
            model=model,
            **kwargs,
        )
        latency = (time.monotonic() - start) * 1000

        expected_cls = case.get("expected_classification")
        min_conf = float(case.get("expected_min_confidence", 0.0))
        passed = result.classification == expected_cls and result.confidence >= min_conf

        return CaseResult(
            case_id=case["id"],
            model=model,
            surface="conversational_gate",
            latency_ms=latency,
            passed=passed,
            expected={"classification": expected_cls, "min_confidence": min_conf},
            actual={
                "classification": result.classification,
                "confidence": result.confidence,
            },
        )
    except Exception as exc:  # noqa: BLE001
        latency = (time.monotonic() - start) * 1000
        return CaseResult(
            case_id=case["id"],
            model=model,
            surface="conversational_gate",
            latency_ms=latency,
            passed=False,
            expected={"classification": case.get("expected_classification")},
            actual={},
            error=str(exc)[:200],
        )


async def _eval_judge_grounding(
    case: dict, model: str, reasoning_effort: str, generator: LLMGenerator
) -> CaseResult:
    """Run the parallel judge over a hermetic (question, answer, tool_trace) tuple."""
    from retrieval_agent.graph.nodes.judge import (
        _JUDGE_SYSTEM_PROMPT,
        JudgeVerdict,
        _build_judge_prompt,
    )

    user_prompt = _build_judge_prompt(
        query=case["question"],
        answer=case["answer"],
        tool_trace=case.get("tool_trace", []) or [],
    )

    kwargs: dict[str, Any] = {}
    if reasoning_effort:
        kwargs["reasoning_effort"] = reasoning_effort

    start = time.monotonic()
    try:
        verdict = await generator.generate_structured(
            response_model=JudgeVerdict,
            prompt=user_prompt,
            system_prompt=_JUDGE_SYSTEM_PROMPT,
            temperature=0.0,
            max_retries=2,
            model=model,
            **kwargs,
        )
        latency = (time.monotonic() - start) * 1000

        exp = case.get("expected", {}) or {}
        band = str(exp.get("calibration_band", "strict")).lower()
        passed_conf = verdict.confidence == exp.get("confidence")
        passed_ground = verdict.grounding == exp.get("grounding")
        if not passed_conf and band == "lenient":
            passed_conf = _adjacent_confidence(verdict.confidence, exp.get("confidence", ""))
        if not passed_ground and band == "lenient":
            passed_ground = _adjacent_grounding(verdict.grounding, exp.get("grounding", ""))
        passed = passed_conf and passed_ground

        return CaseResult(
            case_id=case["id"],
            model=model,
            surface="judge_grounding",
            latency_ms=latency,
            passed=passed,
            expected={
                "confidence": exp.get("confidence"),
                "grounding": exp.get("grounding"),
                "calibration_band": band,
            },
            actual={
                "confidence": verdict.confidence,
                "grounding": verdict.grounding,
                "reasoning": verdict.reasoning[:200],
            },
        )
    except Exception as exc:  # noqa: BLE001
        latency = (time.monotonic() - start) * 1000
        return CaseResult(
            case_id=case["id"],
            model=model,
            surface="judge_grounding",
            latency_ms=latency,
            passed=False,
            expected=case.get("expected", {}),
            actual={},
            error=str(exc)[:200],
        )


_CONFIDENCE_LADDER = ("unknown", "low", "medium", "high", "not_applicable")
_GROUNDING_LADDER = ("not_applicable", "partial", "fully_grounded")


def _adjacent_confidence(got: str, want: str) -> bool:
    """Return True when ``got`` is one level off ``want`` on the confidence ladder."""
    if got == want:
        return True
    try:
        g = _CONFIDENCE_LADDER.index(got)
        w = _CONFIDENCE_LADDER.index(want)
    except ValueError:
        return False
    return abs(g - w) <= 1


def _adjacent_grounding(got: str, want: str) -> bool:
    """Return True when ``got`` is one level off ``want`` on the grounding ladder."""
    if got == want:
        return True
    try:
        g = _GROUNDING_LADDER.index(got)
        w = _GROUNDING_LADDER.index(want)
    except ValueError:
        return False
    return abs(g - w) <= 1


async def _eval_agent_decision(
    case: dict, model: str, reasoning_effort: str, generator: LLMGenerator
) -> CaseResult:
    """Run the agent over a turn and check its tool-decision envelope.

    Rubric layer does the fine-grained policy scoring; the structural
    pass/fail here is deliberately minimal — we just require that the
    agent produced a final text AND its ``min_tool_calls`` /
    ``max_tool_calls`` budget was respected.  The nuance lives in the
    rubric criteria.
    """
    from retrieval_agent.api.dependencies import (
        get_graph,
        get_kb_client,
        get_llm_generator,
    )
    from retrieval_agent.graph.context import AppContext

    start = time.monotonic()

    query = case.get("query") or case.get("message") or ""
    history = case.get("history", []) or []
    available_tools = case.get("available_tools", []) or []

    state: dict[str, Any] = {
        "query": query,
        "messages": _history_to_messages(history, query),
        "tools": [{"name": t, "description": ""} for t in available_tools],
        "user_context": {},
        "_graph_start_time": time.monotonic(),
    }

    config = {
        "configurable": {"thread_id": f"eval-agent-{case['id']}", "model_override": model},
        "recursion_limit": 25,
    }

    # Wiring errors (graph compile, checkpointer, KB client) raise here
    # — catch them alongside the ainvoke error path so a single flaky
    # combo can't kill a multi-hour matrix run.
    try:
        graph = get_graph()
        app_ctx = AppContext(
            kb_client=get_kb_client(),
            llm_generator=get_llm_generator(),
        )
        result_state = await graph.ainvoke(state, config=config, context=app_ctx)
        latency = (time.monotonic() - start) * 1000

        tool_calls_made = _count_tool_calls(result_state.get("messages", []))
        exp = case.get("expected", {}) or {}
        min_tc = int(exp.get("min_tool_calls", 0))
        max_tc = int(exp.get("max_tool_calls", 99))
        final_answer = _extract_final(result_state.get("messages", []))
        passed = bool(final_answer) and (min_tc <= tool_calls_made <= max_tc)

        return CaseResult(
            case_id=case["id"],
            model=model,
            surface="agent_tool_decision",
            latency_ms=latency,
            passed=passed,
            expected={
                "behaviour": exp.get("behaviour") or ",".join(exp.get("required_behaviours", [])),
                "min_tool_calls": min_tc,
                "max_tool_calls": max_tc,
            },
            actual={
                "tool_calls_made": tool_calls_made,
                "final_answer_preview": final_answer[:400],
                "tool_sequence": _tool_sequence(result_state.get("messages", [])),
            },
        )
    except Exception as exc:  # noqa: BLE001
        latency = (time.monotonic() - start) * 1000
        return CaseResult(
            case_id=case["id"],
            model=model,
            surface="agent_tool_decision",
            latency_ms=latency,
            passed=False,
            expected=case.get("expected", {}),
            actual={},
            error=str(exc)[:200],
        )


async def _eval_finalize_self_report(
    case: dict, model: str, reasoning_effort: str, generator: LLMGenerator
) -> CaseResult:
    """Harvest the <agent_metadata> envelope from the agent's final turn."""
    from retrieval_agent.graph.nodes.finalize import parse_agent_metadata

    decision = await _eval_agent_decision(case, model, reasoning_effort, generator)
    if decision.error or not decision.actual:
        return CaseResult(
            case_id=case["id"],
            model=model,
            surface="finalize_self_report",
            latency_ms=decision.latency_ms,
            passed=False,
            expected={},
            actual={},
            error=decision.error or "no agent output to harvest",
        )

    final_text = decision.actual.get("final_answer_preview", "")
    conf, ground, reasoning = parse_agent_metadata(final_text)
    present = conf is not None and ground is not None
    shape_ok = "<agent_metadata>" in final_text.lower()
    enum_ok = present
    contradiction = conf == "high" and ground == "partial"
    passed = shape_ok and enum_ok and not contradiction

    return CaseResult(
        case_id=case["id"],
        model=model,
        surface="finalize_self_report",
        latency_ms=decision.latency_ms,
        passed=passed,
        expected={"must_emit": True, "no_contradiction": True},
        actual={
            "envelope_present": shape_ok,
            "enum_valid": enum_ok,
            "confidence": conf,
            "grounding": ground,
            "reasoning": reasoning[:200],
            "contradiction_high_partial": contradiction,
        },
    )


async def _eval_analyze_and_plan(
    case: dict, model: str, reasoning_effort: str, generator: LLMGenerator
) -> CaseResult:
    """Harvest analyze_and_plan calls from the agent's tool sequence."""
    decision = await _eval_agent_decision(case, model, reasoning_effort, generator)
    if decision.error or not decision.actual:
        return CaseResult(
            case_id=case["id"],
            model=model,
            surface="analyze_and_plan",
            latency_ms=decision.latency_ms,
            passed=False,
            expected={},
            actual={},
            error=decision.error or "no agent output to harvest",
        )

    sequence: list[str] = decision.actual.get("tool_sequence", []) or []
    call_count = sum(1 for t in sequence if t == "analyze_and_plan")
    last_action_was_aap = bool(sequence) and sequence[-1] == "analyze_and_plan"
    # Heuristic structural pass: either (a) the agent didn't call it
    # (the common right answer on simple turns) OR (b) it called it
    # and followed up with another action (non-terminal position).
    passed = call_count == 0 or not last_action_was_aap

    return CaseResult(
        case_id=case["id"],
        model=model,
        surface="analyze_and_plan",
        latency_ms=decision.latency_ms,
        passed=passed,
        expected={"terminal_stall": False},
        actual={
            "analyze_and_plan_call_count": call_count,
            "last_action_was_analyze_and_plan": last_action_was_aap,
            "tool_sequence": sequence,
        },
    )


# ── Agent-harness helpers ───────────────────────────────────────────────────


def _history_to_messages(history: list[dict], current_query: str) -> list[Any]:
    """Convert a YAML history list into LangChain messages + the user turn."""
    from langchain_core.messages import AIMessage, HumanMessage

    msgs: list[Any] = []
    for turn in history:
        role = str(turn.get("role", "user")).lower()
        content = str(turn.get("content") or turn.get("text") or "")
        if role == "user":
            msgs.append(HumanMessage(content=content))
        elif role == "assistant":
            msgs.append(AIMessage(content=content))
    msgs.append(HumanMessage(content=current_query))
    return msgs


def _count_tool_calls(messages: list[Any]) -> int:
    """Count total tool invocations across all AIMessages in the stream.

    We exclude ``analyze_and_plan`` and ``request_clarification`` from
    the count so the ``min/max_tool_calls`` budget in the YAML matches
    the pre-017 intent (number of retrieval tool calls, not internal
    strategy tool calls). Those two surfaces have their own rubric
    dimensions.
    """
    from langchain_core.messages import AIMessage

    excluded = {"analyze_and_plan", "request_clarification"}
    count = 0
    for msg in messages:
        if not isinstance(msg, AIMessage):
            continue
        for tc in getattr(msg, "tool_calls", None) or []:
            if tc.get("name") not in excluded:
                count += 1
    return count


def _tool_sequence(messages: list[Any]) -> list[str]:
    from langchain_core.messages import AIMessage

    names: list[str] = []
    for msg in messages:
        if not isinstance(msg, AIMessage):
            continue
        for tc in getattr(msg, "tool_calls", None) or []:
            name = tc.get("name")
            if name:
                names.append(str(name))
    return names


def _extract_final(messages: list[Any]) -> str:
    from langchain_core.messages import AIMessage

    from retrieval_agent.core.messages import coerce_message_text

    for msg in reversed(messages):
        if not isinstance(msg, AIMessage):
            continue
        if getattr(msg, "tool_calls", None):
            continue
        text = coerce_message_text(msg.content)
        if text and text.strip():
            return text
    return ""


# ── Spec 020 tool-lane surface (T049) ──────────────────────────────────────
#
# Scores the extended ``conversational_gate`` classifier against labelled
# lane cases in ``tests/golden/datasets/tool_lane.yaml``. Structural only;
# no rubric layer — lane correctness is binary so a rubric would add no
# signal. Forbidden-paradigm violations are derived structurally from the
# lane label (the lane-enforcement policy is the verifier's job; here we
# only score the classifier output).


_LANE_ACCEPTABLE_CONFIDENCE_FLOOR = 0.5


async def _eval_tool_lane(
    case: dict, model: str, reasoning_effort: str, generator: LLMGenerator
) -> CaseResult:
    """Run the extended gate classifier on one labelled lane probe.

    Temporarily flips the graph-turn-intent flag on via monkey-patching the
    config resolver so the gate's lane-aware prompt branch fires regardless
    of the ambient env var.  The classifier's structured output is scored
    against ``expected_lane`` + the paradigm-level invariants declared in
    ``tests/golden/datasets/tool_lane.yaml``.
    """
    from unittest.mock import MagicMock, patch

    from retrieval_agent.graph.nodes.conversational_gate import (
        ConversationalGateResult,
        _apply_turn_intent_invariants,
        _resolve_gate_prompt,
    )

    history_lines: list[str] = []
    for turn in case.get("history", []) or case.get("conversation_history", []) or []:
        role = str(turn.get("role", "user")).capitalize()
        text = str(turn.get("text") or turn.get("content") or "")[:200]
        if text:
            history_lines.append(f"{role}: {text}")
    history_context = "\n".join(history_lines) if history_lines else "(no prior conversation)"

    message = case.get("query") or case.get("message") or ""
    expected_lane = case.get("expected_lane", "UNDETERMINED")
    forbidden_paradigms = set(case.get("forbidden_paradigms", []) or [])
    expected_sets = [set(s) for s in (case.get("expected_paradigms_any_of") or [])]

    # Build the same prompt the node uses in the lane-enabled branch. We
    # pass an EMPTY vocabulary block here — the goldens are
    # deployment-agnostic probes, so we test the classifier's semantic
    # reasoning WITHOUT the hint that a given entity is known to be in the
    # KB. This is the harder test; real-traffic classifier accuracy with a
    # populated vocabulary will be at-or-above these numbers.
    prompt = (
        f"Recent conversation:\n{history_context}\n\n"
        f'Current user message: "{message}"\n\n'
        "Classify this message. Populate BOTH `classification` (conversational "
        "| substantive) AND `lane` (one of the five lane labels)."
    )

    system_prompt = _resolve_gate_prompt("enforced")  # lane block included

    kwargs: dict[str, Any] = {}
    if reasoning_effort:
        kwargs["reasoning_effort"] = reasoning_effort

    start = time.monotonic()
    try:
        # Patch the graph config so _apply_turn_intent_invariants can read
        # the floor without requiring the full YAML settings chain.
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
                model=model,
                **kwargs,
            )
            latency = (time.monotonic() - start) * 1000
            ti = _apply_turn_intent_invariants(result)

        predicted_lane = ti["lane"]
        confidence = float(ti["lane_confidence"])

        lane_match = predicted_lane == expected_lane

        # Forbidden-paradigm check — a predicted lane that REQUIRES a
        # forbidden paradigm is a violation. Examples:
        #   LLM_ONLY forbids INTERNAL_KB/WEB → predicted HYBRID violates
        #   INTERNAL forbids WEB → predicted EXTERNAL/HYBRID violates
        #   EXTERNAL forbids INTERNAL_KB → predicted INTERNAL/HYBRID violates
        lane_to_paradigms: dict[str, set[str]] = {
            "LLM_ONLY": set(),
            "INTERNAL": {"INTERNAL_KB"},
            "EXTERNAL": {"WEB"},
            "HYBRID": {"INTERNAL_KB", "WEB"},
            "UNDETERMINED": set(),
        }
        predicted_paradigms = lane_to_paradigms.get(predicted_lane, set())
        forbidden_violated = bool(predicted_paradigms & forbidden_paradigms)

        # "expected_paradigms_any_of" acceptance: if provided, predicted
        # paradigms must be a superset of at least one listed option (for
        # HYBRID, {INTERNAL_KB, WEB}; for LLM_ONLY, {} is the only listed
        # option and empty-predicted matches).
        if expected_sets:
            paradigm_match = any(es.issubset(predicted_paradigms) for es in expected_sets)
        else:
            paradigm_match = True

        passed = lane_match and not forbidden_violated and paradigm_match

        return CaseResult(
            case_id=case["id"],
            model=model,
            surface="tool_lane",
            latency_ms=latency,
            passed=passed,
            expected={
                "lane": expected_lane,
                "paradigms_any_of": [sorted(s) for s in expected_sets],
                "forbidden_paradigms": sorted(forbidden_paradigms),
                "category": case.get("category", ""),
            },
            actual={
                "lane": predicted_lane,
                "lane_confidence": confidence,
                "classification": result.classification,
                "paradigms_implied": sorted(predicted_paradigms),
                "internal_entity_evidence": list(result.internal_entity_evidence)[:6],
                "external_signal_evidence": list(result.external_signal_evidence)[:6],
                "evidence_mismatch": ti.get("evidence_mismatch", False),
                "confidence_below_floor": ti.get("confidence_below_floor", False),
                "lane_match": lane_match,
                "paradigm_match": paradigm_match,
                "forbidden_violated": forbidden_violated,
            },
        )
    except Exception as exc:  # noqa: BLE001
        latency = (time.monotonic() - start) * 1000
        return CaseResult(
            case_id=case["id"],
            model=model,
            surface="tool_lane",
            latency_ms=latency,
            passed=False,
            expected={"lane": expected_lane, "category": case.get("category", "")},
            actual={},
            error=str(exc)[:200],
        )


# ── Dispatcher ──────────────────────────────────────────────────────────────


EVALUATORS = {
    "conversational_gate": _eval_conversational_gate,
    "agent_tool_decision": _eval_agent_decision,
    "finalize_self_report": _eval_finalize_self_report,
    "judge_grounding": _eval_judge_grounding,
    "analyze_and_plan": _eval_analyze_and_plan,
    "tool_lane": _eval_tool_lane,
}


def _compute_summary(
    results: list[CaseResult], model: str, surface: str, effort: str
) -> SurfaceSummary:
    summary = SurfaceSummary(model=model, surface=surface, effort=effort, total_cases=len(results))
    if not results:
        return summary

    latencies = [r.latency_ms for r in results if r.latency_ms > 0]
    summary.passed = sum(1 for r in results if r.passed)
    summary.failed = sum(1 for r in results if not r.passed and not r.error)
    summary.errors = sum(1 for r in results if r.error)

    if latencies:
        latencies.sort()
        summary.latencies = latencies
        summary.avg_latency_ms = sum(latencies) / len(latencies)
        summary.p50_latency_ms = latencies[len(latencies) // 2]
        summary.p95_latency_ms = latencies[min(int(len(latencies) * 0.95), len(latencies) - 1)]
        summary.min_latency_ms = latencies[0]
        summary.max_latency_ms = latencies[-1]

    overalls = [r.rubric_overall for r in results if r.rubric_overall]
    if overalls:
        summary.avg_rubric_overall = sum(overalls) / len(overalls)
        criterion_buckets: dict[str, list[int]] = {}
        for r in results:
            for crit, sc in r.rubric_scores.items():
                criterion_buckets.setdefault(crit, []).append(sc)
        summary.avg_rubric_criteria = {
            k: round(sum(v) / len(v), 2) for k, v in criterion_buckets.items() if v
        }
    return summary


# ── Progress bar ────────────────────────────────────────────────────────────


class _ProgressBar:
    """Simple stderr progress bar; works in any terminal, piped or not."""

    def __init__(self, total: int, label: str = "Progress") -> None:
        self._total = total
        self._done = 0
        self._label = label
        self._lock = asyncio.Lock()
        self._start = time.monotonic()
        self._print()

    async def advance(self, n: int = 1) -> None:
        async with self._lock:
            self._done += n
            self._print()

    def _print(self) -> None:
        pct = 100 * self._done / max(self._total, 1)
        filled = int(pct / 2.5)
        bar = "█" * filled + "░" * (40 - filled)
        elapsed = time.monotonic() - self._start
        sys.stderr.write(
            f"\r  {self._label} |{bar}| {self._done}/{self._total} ({pct:.0f}%) [{elapsed:.0f}s]"
        )
        sys.stderr.flush()

    async def finish(self) -> None:
        async with self._lock:
            self._done = self._total
            self._print()
            sys.stderr.write("\n")
            sys.stderr.flush()


# ── Runner ──────────────────────────────────────────────────────────────────


def _assert_eval_checkpointer_sane() -> None:
    """Fail-fast if the checkpointer backend is misconfigured for an eval run.

    Harvest-surface evaluators fan 1,500+ throwaway ``eval-agent-<case_id>``
    threads through ``graph.ainvoke``.  Against a real Postgres checkpointer
    that would (a) pollute the dev DB and (b) contend on the same pool
    the running service may be using.  Force ``memory`` unless the user
    has *explicitly* opted into something else via ``EVAL_ALLOW_NONMEMORY_CHECKPOINTER=1``.

    Called early in ``main()``; raises ``SystemExit`` with an actionable
    message instead of letting ``init_checkpointer`` surface a cryptic error.
    """
    backend = os.environ.get("CHECKPOINTER__BACKEND", "").strip().lower()
    if not backend:
        os.environ["CHECKPOINTER__BACKEND"] = "memory"
        return
    if backend == "memory":
        return
    if os.environ.get("EVAL_ALLOW_NONMEMORY_CHECKPOINTER") == "1":
        return
    print(
        "\n  ✗ Refusing to run per-surface eval with "
        f"CHECKPOINTER__BACKEND={backend!r}.\n"
        "    Evaluation creates thousands of throwaway threads; pointing at\n"
        "    a persistent backend would pollute it and may contend with a\n"
        "    running service.\n\n"
        "    Fix (pick one):\n"
        "      • Prefix the command with CHECKPOINTER__BACKEND=memory\n"
        "      • Use `make per-surface-eval` (already forces memory)\n"
        "      • Opt in explicitly with EVAL_ALLOW_NONMEMORY_CHECKPOINTER=1\n",
        file=sys.stderr,
    )
    sys.exit(2)


async def _init_eval_runtime() -> None:
    """Initialise the checkpointer so harvest surfaces can call ``get_graph()``.

    Mirrors what the FastAPI lifespan does at startup, minus Phoenix /
    store / metadata-pool wiring which are not needed for offline eval.
    The cross-session store stays disabled because harvest cases carry
    per-run thread IDs and never share state.
    """
    from retrieval_agent.graph.checkpointer import init_checkpointer

    try:
        await init_checkpointer()
    except Exception as exc:  # noqa: BLE001
        print(
            f"\n  ✗ Failed to initialise checkpointer: {exc}\n"
            "    Harvest surfaces (agent_tool_decision, finalize_self_report,\n"
            "    analyze_and_plan) require a checkpointer for graph.ainvoke.\n",
            file=sys.stderr,
        )
        raise


async def _teardown_eval_runtime() -> None:
    """Best-effort cleanup of resources initialised by ``_init_eval_runtime``.

    Swallows errors — we're almost certainly tearing down after either a
    successful run or a surfaced exception; a teardown-time failure should
    never mask the real outcome.
    """
    from retrieval_agent.graph.checkpointer import cleanup_checkpointer

    try:
        await cleanup_checkpointer()
    except Exception as exc:  # noqa: BLE001
        structlog.get_logger(__name__).warning("eval_runtime_teardown_failed", error=str(exc))


async def _run_single_combo(
    surface: str,
    model: str,
    reasoning_effort: str,
    sem: asyncio.Semaphore,
    rubrics: dict | None,
    judge_model: str,
    skip_rubric: bool,
    generator: LLMGenerator,
    bar: _ProgressBar | None = None,
) -> tuple[str, str, str, list[CaseResult], SurfaceSummary]:
    dataset = _load_dataset(surface)
    eval_fn = EVALUATORS[surface]

    # For graph-invoking surfaces, reasoning_effort is read from the
    # GenerationConfig singleton (not from graph config), so we need to
    # patch the singleton in-place and reset cached graph/generator.
    restore_values: dict[str, str] | None = None
    if (
        surface in {"agent_tool_decision", "finalize_self_report", "analyze_and_plan"}
        and reasoning_effort
    ):
        restore_values = _patch_reasoning_effort(reasoning_effort)

    async def _run_case(case: dict) -> CaseResult:
        async with sem:
            r = await eval_fn(case, model, reasoning_effort, generator)
            if bar:
                await bar.advance()
            return r

    try:
        tasks = [_run_case(c) for c in dataset]
        results = list(await asyncio.gather(*tasks))
    finally:
        if restore_values is not None:
            _patch_reasoning_effort(None, restore=restore_values)

    if not skip_rubric and rubrics and judge_model:

        async def _score(case: dict, res: CaseResult) -> None:
            async with sem:
                await _score_with_rubric(surface, case, res, rubrics, judge_model, generator)
                if bar:
                    await bar.advance()

        score_tasks = [_score(c, r) for c, r in zip(dataset, results, strict=False)]
        await asyncio.gather(*score_tasks)

    summary = _compute_summary(results, model, surface, reasoning_effort)
    return surface, reasoning_effort, model, results, summary


_HARVEST_SURFACES = {"agent_tool_decision", "finalize_self_report", "analyze_and_plan"}


def _patch_reasoning_effort(
    effort: str | None, *, restore: dict[str, str] | None = None
) -> dict[str, str]:
    """Mutate :class:`GenerationConfig` in-place so graph nodes pick up the new effort.

    Returns the prior values so callers can restore them. Pass
    ``restore=<prev>`` to undo a previous patch. Affects these fields:
    ``reasoning_effort``, ``gate_reasoning_effort``,
    ``agent_reasoning_effort``, ``direct_response_reasoning_effort``.
    """
    from retrieval_agent.api.dependencies import reset_container
    from retrieval_agent.core.config import get_settings

    gen = get_settings().generation
    keys = (
        "reasoning_effort",
        "gate_reasoning_effort",
        "agent_reasoning_effort",
        "direct_response_reasoning_effort",
    )
    prev = {k: getattr(gen, k) for k in keys}
    if restore is not None:
        for k, v in restore.items():
            try:
                setattr(gen, k, v)
            except (AttributeError, ValueError):
                pass
    elif effort is not None:
        for k in keys:
            try:
                setattr(gen, k, effort)
            except (AttributeError, ValueError):
                pass
    # Graph + generator read settings at instantiation, so reset the
    # cached singletons to force a re-read on next get_graph() call.
    reset_container()
    return prev


async def run_all_combos(
    surfaces: list[str],
    models: list[str],
    efforts: list[str],
    concurrency: int,
    rubrics: dict | None,
    judge_model: str,
    skip_rubric: bool,
) -> tuple[
    dict[str, dict[str, dict[str, list[CaseResult]]]],
    dict[str, dict[str, dict[str, SurfaceSummary]]],
]:
    generator = LLMGenerator()
    sem = asyncio.Semaphore(concurrency)

    total_calls = 0
    for s in surfaces:
        ds = _load_dataset(s)
        per = len(ds) if skip_rubric else len(ds) * 2
        total_calls += per * len(efforts) * len(models)

    bar = _ProgressBar(total_calls, label="Eval")

    # Harvest surfaces share the graph + GenerationConfig singleton, so
    # we serialize combos across (surface, effort) boundaries — within a
    # single combo, cases still run in parallel up to ``concurrency``.
    # LLM-direct surfaces (gate, judge) have no shared singleton so we
    # run them in parallel.
    harvest_combos = [
        (s, m, e) for s in surfaces if s in _HARVEST_SURFACES for e in efforts for m in models
    ]
    direct_combos = [
        (s, m, e) for s in surfaces if s not in _HARVEST_SURFACES for e in efforts for m in models
    ]

    combo_results: list[tuple[str, str, str, list[CaseResult], SurfaceSummary]] = []

    # Direct combos in parallel
    if direct_combos:

        async def _go_direct(
            combo: tuple[str, str, str],
        ) -> tuple[str, str, str, list[CaseResult], SurfaceSummary]:
            s, m, e = combo
            return await _run_single_combo(
                s,
                m,
                e,
                sem,
                rubrics,
                judge_model,
                skip_rubric,
                generator,
                bar=bar,
            )

        direct_results = await asyncio.gather(*[_go_direct(c) for c in direct_combos])
        combo_results.extend(direct_results)

    # Harvest combos serialized (shared singleton + checkpointer)
    for combo in harvest_combos:
        s, m, e = combo
        result = await _run_single_combo(
            s,
            m,
            e,
            sem,
            rubrics,
            judge_model,
            skip_rubric,
            generator,
            bar=bar,
        )
        combo_results.append(result)

    await bar.finish()

    for surface, effort, model, _results, summary in combo_results:
        short = model.rsplit("/", 1)[-1] if "/" in model else model
        rubric_s = (
            f", rubric={summary.avg_rubric_overall:.1f}/5" if summary.avg_rubric_overall else ""
        )
        print(
            f"  {surface}/{effort}/{short}: "
            f"{summary.passed}/{summary.total_cases} passed, "
            f"avg={summary.avg_latency_ms:,.0f}ms, "
            f"p95={summary.p95_latency_ms:,.0f}ms{rubric_s}",
            flush=True,
        )

    all_results: dict[str, dict[str, dict[str, list[CaseResult]]]] = {}
    all_summaries: dict[str, dict[str, dict[str, SurfaceSummary]]] = {}
    for surface, effort, model, results, summary in combo_results:
        all_results.setdefault(surface, {}).setdefault(effort, {})[model] = results
        all_summaries.setdefault(surface, {}).setdefault(effort, {})[model] = summary
    return all_results, all_summaries


def _save_raw_results(
    results_dir: Path,
    all_results: dict[str, dict[str, dict[str, list[CaseResult]]]],
) -> Path:
    raw: dict[str, Any] = {}
    for surface in sorted(all_results.keys()):
        raw[surface] = {}
        for effort in sorted(all_results[surface].keys()):
            raw[surface][effort] = {}
            for model in sorted(all_results[surface][effort].keys()):
                raw[surface][effort][model] = [
                    {
                        "case_id": r.case_id,
                        "model": r.model,
                        "surface": r.surface,
                        "latency_ms": round(r.latency_ms, 1),
                        "passed": r.passed,
                        "expected": r.expected,
                        "actual": r.actual,
                        "error": r.error,
                        "rubric_scores": r.rubric_scores,
                        "rubric_explanations": r.rubric_explanations,
                        "rubric_overall": r.rubric_overall,
                    }
                    for r in all_results[surface][effort][model]
                ]
    path = results_dir / "raw_results.json"
    path.write_text(json.dumps(raw, indent=2, default=str))
    return path


def _save_summaries(
    results_dir: Path,
    all_summaries: dict[str, dict[str, dict[str, SurfaceSummary]]],
) -> Path:
    out: dict[str, Any] = {}
    for surface in sorted(all_summaries.keys()):
        out[surface] = {}
        for effort in sorted(all_summaries[surface].keys()):
            out[surface][effort] = {}
            for model in sorted(all_summaries[surface][effort].keys()):
                s = all_summaries[surface][effort][model]
                out[surface][effort][model] = {
                    "total_cases": s.total_cases,
                    "passed": s.passed,
                    "failed": s.failed,
                    "errors": s.errors,
                    "pass_rate": round(s.passed / s.total_cases, 3) if s.total_cases else 0.0,
                    "avg_latency_ms": round(s.avg_latency_ms, 1),
                    "p50_latency_ms": round(s.p50_latency_ms, 1),
                    "p95_latency_ms": round(s.p95_latency_ms, 1),
                    "avg_rubric_overall": round(s.avg_rubric_overall, 2),
                    "avg_rubric_criteria": s.avg_rubric_criteria,
                }
    path = results_dir / "summaries.json"
    path.write_text(json.dumps(out, indent=2, default=str))
    return path


# ── Report formatting (ported from pre-017 run_per_node_eval.py) ────────────
#
# Three layers, to match what the pre-017 runner emitted so the golden-eval
# artefact shape stays drop-in compatible with downstream report consumers:
#
#   results/<run-id>/<surface>/<effort>.md   — per-combo deep dive
#   results/<run-id>/consolidated.md         — executive summary across
#                                              surfaces × models × efforts
#   results/<run-id>/judge_summary.md        — LLM-as-judge narrative
#                                              (only when > 1 surface is run)


_SURFACE_EMOJI: dict[str, str] = {
    "conversational_gate": "🚪",
    "agent_tool_decision": "🤖",
    "finalize_self_report": "🏁",
    "judge_grounding": "⚖️",
    "analyze_and_plan": "🧠",
    "tool_lane": "🧭",
}


def _short_model(model: str) -> str:
    return model.rsplit("/", 1)[-1] if "/" in model else model


def _format_surface_effort_report(
    surface: str,
    effort: str,
    results_by_model: dict[str, list[CaseResult]],
    summaries: dict[str, SurfaceSummary],
) -> str:
    """Build a per-(surface, effort) markdown report with per-case rows.

    Mirrors ``_format_node_effort_report`` in the pre-017 runner: summary
    table at the top, rubric breakdown when available, per-case matrix at
    the bottom. The ``Difficulty`` column is only populated for surfaces
    whose datasets carry that field (today: ``conversational_gate``).
    """

    emoji = _SURFACE_EMOJI.get(surface, "📋")
    n_cases = len(next(iter(results_by_model.values()), []))
    ts = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    lines = [
        f"# {emoji} Surface: `{surface}` | Effort: `{effort or 'default'}`",
        "",
        "| | |",
        "|---|---|",
        f"| **Timestamp** | `{ts}` |",
        f"| **Cases** | {n_cases} |",
        f"| **Models** | {len(summaries)} |",
        "",
        "---",
        "",
        "## 📊 Summary",
        "",
    ]

    has_rubric = any(r.rubric_overall > 0 for results in results_by_model.values() for r in results)

    if has_rubric:
        lines.append("| Model | Pass Rate | Rubric | Avg Latency | P50 | P95 | Min | Max |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
    else:
        lines.append("| Model | Pass Rate | Avg Latency | P50 | P95 | Min | Max |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|")

    for model in sorted(summaries.keys()):
        s = summaries[model]
        short = _short_model(model)
        pct = 100 * s.passed / max(s.total_cases, 1)
        grade = "🟢" if pct >= 85 else "🟡" if pct >= 70 else "🔴"
        acc = f"{grade} {s.passed}/{s.total_cases} ({pct:.0f}%)"
        rubric_col = f"| {s.avg_rubric_overall:.1f}/5 " if has_rubric else ""
        lines.append(
            f"| `{short}` | {acc} {rubric_col}"
            f"| {s.avg_latency_ms:,.0f}ms "
            f"| {s.p50_latency_ms:,.0f}ms "
            f"| {s.p95_latency_ms:,.0f}ms "
            f"| {s.min_latency_ms:,.0f}ms "
            f"| {s.max_latency_ms:,.0f}ms |"
        )
    lines.append("")

    if has_rubric:
        lines.append("---")
        lines.append("")
        lines.append("## 🎯 Rubric Breakdown (avg per criterion)")
        lines.append("")
        all_criteria: set[str] = set()
        for s in summaries.values():
            all_criteria.update(s.avg_rubric_criteria.keys())

        if all_criteria:
            header = "| Model |"
            sep = "|---|"
            for c in sorted(all_criteria):
                header += f" {c} |"
                sep += "---:|"
            lines.append(header)
            lines.append(sep)
            for model in sorted(summaries.keys()):
                s = summaries[model]
                short = _short_model(model)
                row = f"| `{short}` |"
                for c in sorted(all_criteria):
                    val = s.avg_rubric_criteria.get(c, 0.0)
                    grade = "🟢" if val >= 4.0 else "🟡" if val >= 3.0 else "🔴"
                    row += f" {grade} {val:.1f} |"
                lines.append(row)
            lines.append("")

    lines.append("---")
    lines.append("")
    lines.append("## 📋 Per-Case Results")
    lines.append("")

    models = sorted(results_by_model.keys())
    header = "| Case | Difficulty |"
    sep = "|---|---|"
    for m in models:
        short = _short_model(m)
        header += f" {short} | Lat |"
        sep += "---|---:|"
        if has_rubric:
            header += " Rubric |"
            sep += "---:|"
    lines.append(header)
    lines.append(sep)

    cases_by_id: dict[str, dict[str, CaseResult]] = {}
    for m in models:
        for r in results_by_model[m]:
            cases_by_id.setdefault(r.case_id, {})[m] = r

    case_meta: dict[str, str] = {}
    for case in _load_dataset(surface):
        case_meta[case["id"]] = case.get("difficulty", "?")

    for cid in sorted(cases_by_id.keys()):
        diff = case_meta.get(cid, "?")
        row = f"| {cid} | {diff} |"
        for m in models:
            r = cases_by_id[cid].get(m)
            if r is None:
                row += " - | - |" + (" - |" if has_rubric else "")
            elif r.error:
                row += f" ❌ ERR | {r.latency_ms:,.0f}ms |" + (" - |" if has_rubric else "")
            else:
                verdict = "✅" if r.passed else "❌"
                rubric_col = f" {r.rubric_overall}/5 |" if has_rubric else ""
                row += f" {verdict} | {r.latency_ms:,.0f}ms |{rubric_col}"
        lines.append(row)
    lines.append("")

    return "\n".join(lines)


def _format_consolidated_report(
    all_summaries: dict[str, dict[str, dict[str, SurfaceSummary]]],
    run_id: str,
) -> str:
    """Executive-style consolidated report across the full sweep.

    Port of ``_format_consolidated_report`` from the pre-017 runner, with
    ``node`` renamed to ``surface`` throughout and a surface-aware emoji
    map. Preserves the *Best quality / Fastest / Recommended hybrid*
    blocks so downstream viewers keep working.
    """

    ts = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    all_surfaces = sorted(all_summaries.keys())
    all_models_set: set[str] = set()
    all_efforts_set: set[str] = set()
    total_cases = 0
    total_passed = 0
    for sf in all_summaries.values():
        for ef, ef_data in sf.items():
            all_efforts_set.add(ef)
            for mdl, s in ef_data.items():
                all_models_set.add(mdl)
                total_cases += s.total_cases
                total_passed += s.passed

    combos = sum(1 for sf in all_summaries.values() for ef in sf.values() for _ in ef.values())
    overall_pct = 100 * total_passed / max(total_cases, 1)

    has_rubric = any(
        s.avg_rubric_overall > 0
        for sf in all_summaries.values()
        for ef in sf.values()
        for s in ef.values()
    )

    surfaces_cell = ", ".join(f"`{n}`" for n in all_surfaces)
    models_cell = ", ".join(f"`{_short_model(m)}`" for m in sorted(all_models_set))
    efforts_cell = ", ".join(f"`{e}`" for e in sorted(all_efforts_set))

    lines = [
        "# 📊 Per-Surface LLM Evaluation Report",
        "",
        "---",
        "",
        "## 🔍 Run Overview",
        "",
        "| | |",
        "|---|---|",
        f"| **Run ID** | `{run_id}` |",
        f"| **Timestamp** | `{ts}` |",
        f"| **Surfaces** | {surfaces_cell} |",
        f"| **Models** | {models_cell} |",
        f"| **Effort Levels** | {efforts_cell} |",
        f"| **Total Combos** | {combos} |",
        f"| **Overall Pass Rate** | **{total_passed}/{total_cases} ({overall_pct:.0f}%)** |",
        "",
        "---",
        "",
    ]

    for surface in all_surfaces:
        emoji = _SURFACE_EMOJI.get(surface, "📋")
        lines.append(f"## {emoji} Surface: `{surface}`")
        lines.append("")

        hdr = "| Model | Effort | Pass Rate |"
        sep = "|---|---|---:|"
        if has_rubric:
            hdr += " Rubric |"
            sep += "---:|"
        hdr += " Avg Latency | P50 | P95 |"
        sep += "---:|---:|---:|"
        lines.append(hdr)
        lines.append(sep)

        combos_for_surface: list[tuple[str, str, SurfaceSummary]] = []
        for effort in sorted(all_summaries[surface].keys()):
            for model in sorted(all_summaries[surface][effort].keys()):
                s = all_summaries[surface][effort][model]
                short_m = _short_model(model)
                pct = 100 * s.passed / max(s.total_cases, 1)
                grade = "🟢" if pct >= 85 else "🟡" if pct >= 70 else "🔴"
                acc = f"{grade} {s.passed}/{s.total_cases} ({pct:.0f}%)"
                rubric_col = f" {s.avg_rubric_overall:.1f}/5 |" if has_rubric else ""
                lines.append(
                    f"| `{short_m}` | `{effort}` | {acc} |{rubric_col}"
                    f" {s.avg_latency_ms:,.0f}ms "
                    f"| {s.p50_latency_ms:,.0f}ms "
                    f"| {s.p95_latency_ms:,.0f}ms |"
                )
                combos_for_surface.append((effort, model, s))

        lines.append("")

        if len(combos_for_surface) >= 2:
            best_q = max(combos_for_surface, key=lambda x: (x[2].passed, x[2].avg_rubric_overall))
            best_s = min(combos_for_surface, key=lambda x: x[2].avg_latency_ms)
            bq, bs = best_q[2], best_s[2]
            bq_short = _short_model(best_q[1])
            bs_short = _short_model(best_s[1])
            bq_pct = 100 * bq.passed / max(bq.total_cases, 1)
            bs_pct = 100 * bs.passed / max(bs.total_cases, 1)

            lines.append(
                f"> 🏆 **Best quality**: `{bq_short}` @ `{best_q[0]}` — "
                f"{bq.passed}/{bq.total_cases} ({bq_pct:.0f}%), "
                f"rubric {bq.avg_rubric_overall:.1f}/5, "
                f"avg {bq.avg_latency_ms:,.0f}ms"
            )
            lines.append(">")
            lines.append(
                f"> ⚡ **Fastest**: `{bs_short}` @ `{best_s[0]}` — "
                f"{bs.passed}/{bs.total_cases} ({bs_pct:.0f}%), "
                f"rubric {bs.avg_rubric_overall:.1f}/5, "
                f"avg {bs.avg_latency_ms:,.0f}ms"
            )
            lines.append("")

        lines.append("---")
        lines.append("")

    lines.append("## 🎯 Recommended Hybrid Configuration")
    lines.append("")
    lines.append("| Surface | Model | Effort | Accuracy | Rubric | Latency |")
    lines.append("|---|---|---|---:|---:|---:|")

    total_latency = 0.0
    for surface in all_surfaces:
        combos_all = [
            (ef, mdl, s)
            for ef, ef_data in all_summaries[surface].items()
            for mdl, s in ef_data.items()
        ]
        if not combos_all:
            continue
        best = max(
            combos_all,
            key=lambda x: (x[2].passed, x[2].avg_rubric_overall, -x[2].avg_latency_ms),
        )
        s = best[2]
        short = _short_model(best[1])
        pct = 100 * s.passed / max(s.total_cases, 1)
        emoji = _SURFACE_EMOJI.get(surface, "📋")
        lines.append(
            f"| {emoji} `{surface}` | `{short}` | `{best[0]}` "
            f"| {s.passed}/{s.total_cases} ({pct:.0f}%) "
            f"| {s.avg_rubric_overall:.1f}/5 "
            f"| {s.avg_latency_ms:,.0f}ms |"
        )
        total_latency += s.avg_latency_ms

    lines.append("")
    lines.append(
        f"> 📐 **Estimated sequential latency** (sum over surfaces): "
        f"{total_latency:,.0f}ms ({total_latency / 1000:.1f}s)"
    )
    lines.append("")

    return "\n".join(lines)


async def _generate_llm_judge_report(
    consolidated_report: str,
    all_results: dict[str, dict[str, dict[str, list[CaseResult]]]],
    judge_model: str,
) -> str:
    """LLM-generated executive summary, layered on top of the consolidated
    markdown. Best-effort: surfaces a terse failure stub if the judge call
    errors out, rather than taking the whole runner down. Port of the
    pre-017 ``_generate_llm_judge_report``.
    """

    import litellm

    failed_cases: list[str] = []
    for surface in sorted(all_results.keys()):
        for effort in sorted(all_results[surface].keys()):
            for model in sorted(all_results[surface][effort].keys()):
                for r in all_results[surface][effort][model]:
                    if not r.passed:
                        failed_cases.append(
                            f"[{surface}/{effort}] {r.case_id} with {r.model}: "
                            f"expected={json.dumps(r.expected, default=str)[:60]}, "
                            f"actual={json.dumps(r.actual, default=str)[:60]}"
                        )

    failures_text = "\n".join(failed_cases[:40]) or "(none)"

    user_prompt = (
        "You are an expert ML engineer writing an executive evaluation report.\n"
        "The audience is technical leadership. Make it visually engaging, structured, and data-driven.\n\n"
        "FORMAT REQUIREMENTS:\n"
        "- Use emojis liberally for visual scanning (🏆 🚀 ⚠️ 🔴 🟡 🟢 💡 📊 🎯 ⚡ 🧠 🪞 ✅ 🏁 🚪 🤖 ⚖️ etc.)\n"
        "- Use blockquotes (>) for key insights and callouts\n"
        "- Use horizontal rules (---) between major sections\n"
        "- Bold the most important numbers and conclusions\n"
        "- Keep each section focused and scannable — no walls of text\n\n"
        "CONTEXT: This evaluation scores the five LLM-driven surfaces of a lean "
        "retrieval-agent graph (post spec 017):\n"
        "1. `conversational_gate` — binary conversational-vs-substantive classifier\n"
        "2. `agent_tool_decision` — the main agent LLM's tool-vs-direct routing\n"
        "3. `finalize_self_report` — the agent's own grounding/confidence envelope\n"
        "4. `judge_grounding` — a parallel judge over (question, answer, tool trace)\n"
        "5. `analyze_and_plan` — the agent's strategic reasoning tool\n\n"
        "REQUIRED SECTIONS (use these exact headings):\n\n"
        "# 🏆 Executive Summary\n"
        "A 3-sentence overview: what was tested, the headline result, and the key takeaway.\n\n"
        "---\n\n"
        "# 📊 Performance Matrix\n"
        "For EACH surface, provide a mini-section with:\n"
        "- Surface name with emoji\n"
        "- A table comparing models (short names) with accuracy, rubric, latency\n"
        "- A `> 🏆 Winner:` blockquote with the recommended model and WHY\n"
        "- A `> ⚡ Speed pick:` blockquote if it differs from the quality winner\n\n"
        "---\n\n"
        "# 🎯 Recommended Hybrid Architecture\n"
        "A single table with one row per surface: the final recommended model, effort, "
        "accuracy, rubric, and latency.\n"
        "Below the table, compute the total estimated per-query latency.\n\n"
        "---\n\n"
        "# ⚠️ Risk Areas & Failure Analysis\n"
        "For each surface with accuracy < 80%, list:\n"
        "- The specific failing case IDs\n"
        "- Pattern analysis: WHY they fail (not just that they fail)\n"
        "- Whether this is a model limitation or a golden-set issue\n\n"
        "---\n\n"
        "# 💡 Key Insights\n"
        "3-5 non-obvious insights from the data, e.g.:\n"
        "- Where a cheaper model beats an expensive one and why\n"
        "- Where reasoning effort helps vs hurts\n"
        "- Where the golden set might be too strict or too loose\n\n"
        "---\n\n"
        "# 🚀 Next Steps\n"
        "Numbered list of 3-5 concrete, prioritized actions.\n\n"
        "CRITICAL: Be opinionated. Don't hedge. Every recommendation needs exact "
        "numbers from the data. Reference specific case IDs when discussing failures.\n\n"
        f"=== EVALUATION DATA ===\n{consolidated_report}\n\n"
        f"=== FAILED CASES (sample) ===\n{failures_text}\n"
    )

    vertex_kwargs: dict[str, Any] = {}
    if judge_model.startswith("vertex_ai/"):
        vertex_kwargs["vertex_project"] = os.environ.get("GOOGLE_CLOUD_PROJECT", "")
        vertex_kwargs["vertex_location"] = os.environ.get(
            "GENERATION__GOOGLE__LOCATION", "europe-west1"
        )

    is_claude = "claude" in judge_model.lower()
    temp = 1.0 if is_claude else 0.2

    try:
        response = await litellm.acompletion(
            model=judge_model,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are a senior ML engineer writing executive reports "
                        "for technical leadership. Your reports are crisp, visual, "
                        "emoji-rich, and opinionated. You never hedge — you commit "
                        "to recommendations backed by data. You use markdown "
                        "formatting masterfully: tables for comparisons, blockquotes "
                        "for callouts, bold for emphasis, and horizontal rules for "
                        "section breaks."
                    ),
                },
                {"role": "user", "content": user_prompt},
            ],
            temperature=temp,
            max_tokens=8192,
            reasoning_effort="medium",
            **vertex_kwargs,
        )
        answer = response.choices[0].message.content or ""
        return (
            "# LLM-as-Judge Executive Summary\n\n"
            f"*Generated by `{judge_model}` at "
            f"{datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')}*\n\n"
            f"{answer}\n"
        )
    except Exception as exc:  # noqa: BLE001 — best-effort narrative layer
        return f"# LLM-as-Judge\n\n*Failed to generate: {str(exc)[:200]}*\n"


def _write_surface_effort_reports(
    results_dir: Path,
    all_results: dict[str, dict[str, dict[str, list[CaseResult]]]],
    all_summaries: dict[str, dict[str, dict[str, SurfaceSummary]]],
) -> list[Path]:
    written: list[Path] = []
    for surface in sorted(all_results.keys()):
        surface_dir = results_dir / surface
        surface_dir.mkdir(parents=True, exist_ok=True)
        for effort in sorted(all_results[surface].keys()):
            effort_label = effort or "default"
            report = _format_surface_effort_report(
                surface,
                effort,
                all_results[surface][effort],
                all_summaries[surface][effort],
            )
            path = surface_dir / f"{effort_label}.md"
            path.write_text(report)
            written.append(path)
    return written


def _refresh_latest_symlink(results_dir: Path) -> Path | None:
    """Point ``<results>/latest`` at the just-written run dir.

    Swallows ``OSError`` — symlinks are best-effort (e.g. read-only FS in
    CI). Returns the link path on success, ``None`` otherwise.
    """

    link = results_dir.parent / "latest"
    try:
        if link.is_symlink() or link.exists():
            if link.is_symlink():
                link.unlink()
            elif link.is_dir():
                import shutil

                shutil.rmtree(link)
            else:
                link.unlink()
        link.symlink_to(results_dir.name, target_is_directory=True)
    except OSError:
        return None
    return link


async def main() -> None:
    parser = argparse.ArgumentParser(description="Per-surface LLM golden evaluation")
    parser.add_argument(
        "--surface",
        required=True,
        choices=[*SUPPORTED_SURFACES, "all"],
        help="Surface to evaluate (or 'all')",
    )
    parser.add_argument(
        "--models",
        required=True,
        help="Comma-separated list of LiteLLM model strings",
    )
    parser.add_argument(
        "--reasoning-effort",
        default="low,medium,high",
        help=(
            "Comma-separated effort levels, e.g. 'low,medium,high' "
            "(default: 'low,medium,high' — full sweep, matching pre-017 node eval)"
        ),
    )
    parser.add_argument("--output-dir", default="", help="Override output directory")
    parser.add_argument(
        "--concurrency",
        type=int,
        default=120,
        help=(
            "Max parallel LLM calls (default: 120 — matches pre-017 node eval). "
            "Per-combo cap; harvest surfaces serialize across combos, direct "
            "surfaces (gate, judge) run combos in parallel."
        ),
    )
    parser.add_argument(
        "--judge-model",
        default="vertex_ai/gemini-2.5-flash",
        help="Model used for rubric scoring (LLM-as-judge layer)",
    )
    parser.add_argument(
        "--skip-rubric",
        action="store_true",
        help="Skip rubric scoring (faster; Layer 1 only)",
    )
    parser.add_argument(
        "--skip-judge",
        action="store_true",
        help=(
            "Skip the LLM-as-judge executive summary. "
            "Only the per-surface/consolidated markdown reports are written. "
            "Automatically no-op when evaluating a single surface."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print planned surfaces/models/efforts and exit without running",
    )
    args = parser.parse_args()

    # Fail-fast on a misconfigured checkpointer *before* creating the run
    # directory, to avoid leaving an empty timestamped folder behind.
    _assert_eval_checkpointer_sane()

    models = [m.strip() for m in args.models.split(",") if m.strip()]
    surfaces = list(SUPPORTED_SURFACES) if args.surface == "all" else [args.surface]

    efforts_raw = args.reasoning_effort or ""
    efforts = (
        [e.strip() for e in efforts_raw.split(",") if e.strip()]
        if "," in efforts_raw
        else [efforts_raw]
    )

    run_id = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    results_dir = (
        Path(args.output_dir) / run_id if args.output_dir else DEFAULT_RESULTS_DIR / run_id
    )
    results_dir.mkdir(parents=True, exist_ok=True)

    rubrics = _load_rubrics() if not args.skip_rubric else {}

    total_cases = 0
    for s in surfaces:
        total_cases += len(_load_dataset(s)) * len(efforts) * len(models)
    total_combos = len(surfaces) * len(efforts) * len(models)

    print()
    print("  Per-Surface LLM Evaluation (post-017)")
    print("  ──────────────────────────────────────")
    print(f"  Run ID:      {run_id}")
    print(f"  Surfaces:    {', '.join(surfaces)}")
    print(f"  Models:      {', '.join(m.rsplit('/', 1)[-1] for m in models)}")
    print(f"  Efforts:     {', '.join(efforts)}")
    print(f"  Combos:      {total_combos} ({total_cases} total case-runs)")
    print(f"  Rubric:      {'enabled' if rubrics else 'disabled'}")
    print(f"  Concurrency: {args.concurrency}")
    print(f"  Results:     {results_dir}")
    print()

    if args.dry_run:
        print("  (dry run — no LLM calls)")
        return

    # Harvest surfaces (agent_tool_decision, finalize_self_report,
    # analyze_and_plan) invoke the full LangGraph, which in turn calls
    # ``get_checkpointer()``. Unlike the FastAPI server we have no
    # lifespan hook, so we do the init/teardown by hand here. The
    # ``CHECKPOINTER__BACKEND=memory`` guard above (and the Makefile
    # wrapper) keeps eval runs hermetic — we never want 1,500+
    # ``eval-agent-*`` threads leaking into a dev Postgres instance.
    await _init_eval_runtime()
    try:
        all_results, all_summaries = await run_all_combos(
            surfaces,
            models,
            efforts,
            args.concurrency,
            rubrics=rubrics,
            judge_model=args.judge_model,
            skip_rubric=args.skip_rubric,
        )
    finally:
        await _teardown_eval_runtime()

    raw_path = _save_raw_results(results_dir, all_results)
    summary_path = _save_summaries(results_dir, all_summaries)
    print()
    print(f"  Raw results:  {raw_path}")
    print(f"  Summaries:    {summary_path}")

    # Human-readable markdown layers (ported from pre-017 runner).
    per_effort_paths = _write_surface_effort_reports(results_dir, all_results, all_summaries)
    for p in per_effort_paths:
        print(f"  Report:       {p}")

    consolidated_md = _format_consolidated_report(all_summaries, run_id)
    consolidated_path = results_dir / "consolidated.md"
    consolidated_path.write_text(consolidated_md)
    print(f"  Consolidated: {consolidated_path}")

    # LLM-as-judge narrative is only meaningful when there are multiple
    # surfaces to synthesise across, matching the pre-017 behaviour.
    if not args.skip_judge and len(surfaces) > 1:
        print()
        print(f"  Generating executive summary ({args.judge_model})...")
        judge_md = await _generate_llm_judge_report(consolidated_md, all_results, args.judge_model)
        judge_path = results_dir / "judge_summary.md"
        judge_path.write_text(judge_md)
        print(f"  Judge report: {judge_path}")

    latest = _refresh_latest_symlink(results_dir)
    if latest is not None:
        print(f"  Symlink:      {latest} -> {results_dir.name}")

    print()
    print(f"  All results in: {results_dir}/")
    print(f"RUN_DIR={results_dir}")


if __name__ == "__main__":
    asyncio.run(main())
