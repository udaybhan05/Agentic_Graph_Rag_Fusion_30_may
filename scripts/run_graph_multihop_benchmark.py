"""Drive graph-search benchmark questions through the live retrieval graph.

Reads a JSON list of strings or ``{question: str, ...}`` objects from
``--questions``, invokes the graph once per entry, and writes
per-question metrics to ``--out``.

Output entry shape::

    {
      "question": str,
      "grounded_answer": bool,
      "hit_repair_loop": bool,
      "latency_ms": float,
      "hop_count_max": int,
      "used_variable_length": bool,
      "truncated": bool,
      "error": str | None,
    }

Pair with ``scripts/compare_benchmark.py`` to check two runs against
the configured regression gates.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path
from typing import Any


async def _run_one(question: str) -> dict[str, Any]:
    # Graph construction pulls Vertex AI + AKB + checkpointer config,
    # so we defer the import until the harness actually runs.
    from retrieval_agent.graph.build import build_graph  # type: ignore[import-not-found]

    start = time.perf_counter()
    error: str | None = None
    grounded = False
    hit_repair_loop = False
    hop_count_max = 1
    used_variable_length = False
    truncated = False

    try:
        graph = await build_graph()
        state = await graph.ainvoke({"question": question})
        judge = (state or {}).get("judge", {})
        grounded = bool(judge.get("grounded"))
        tool_meta = (state or {}).get("tool_output_meta") or []
        for meta in tool_meta:
            if not isinstance(meta, dict):
                continue
            if meta.get("tool") != "graph_search":
                continue
            hit_repair_loop = hit_repair_loop or bool(meta.get("repair_attempted"))
            hop_count_max = max(hop_count_max, int(meta.get("hop_count_max") or 1))
            used_variable_length = used_variable_length or bool(
                meta.get("used_variable_length")
            )
            truncated = truncated or bool(meta.get("truncated"))
    except Exception as exc:  # noqa: BLE001
        error = f"{type(exc).__name__}: {exc}"

    latency_ms = (time.perf_counter() - start) * 1000.0
    return {
        "question": question,
        "grounded_answer": grounded,
        "hit_repair_loop": hit_repair_loop,
        "latency_ms": round(latency_ms, 2),
        "hop_count_max": hop_count_max,
        "used_variable_length": used_variable_length,
        "truncated": truncated,
        "error": error,
    }


async def _run_all(questions: list[str], out_path: Path) -> None:
    results: list[dict[str, Any]] = []
    for q in questions:
        entry = await _run_one(q)
        results.append(entry)
        print(
            f"[{len(results)}/{len(questions)}] "
            f"grounded={entry['grounded_answer']} "
            f"repair={entry['hit_repair_loop']} "
            f"latency_ms={entry['latency_ms']} "
            f"hop_max={entry['hop_count_max']}"
        )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {len(results)} entries → {out_path}")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--questions",
        required=True,
        type=Path,
        help="Path to a JSON file containing either a list of strings or "
        "a list of {question: str} objects.",
    )
    parser.add_argument(
        "--out",
        required=True,
        type=Path,
        help="Path to write the per-question metrics JSON.",
    )
    return parser.parse_args()


def _load_questions(path: Path) -> list[str]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    out: list[str] = []
    for item in raw:
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict) and isinstance(item.get("question"), str):
            out.append(item["question"])
    if not out:
        raise SystemExit(f"No questions loaded from {path}")
    return out


def main() -> None:
    args = _parse_args()
    questions = _load_questions(args.questions)
    asyncio.run(_run_all(questions, args.out))


if __name__ == "__main__":
    main()
