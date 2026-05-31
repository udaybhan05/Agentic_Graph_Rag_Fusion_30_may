"""Smoke-check the retrieval-agent HTTP surface with normal + multi-hop queries.

Usage::

    python scripts/smoke_multihop_live.py
"""

from __future__ import annotations

import json
import os
import time
import uuid
from typing import Any

import httpx

BASE = os.environ.get("LRA_BASE", "http://localhost:8005")

# Minimal AG-UI tool payload: the server routes on ``name`` only, so we
# hand-roll stub descriptors instead of fetching ``/api/glass-box/tools``
# on every call.
EMAGINE_TOOLS: list[dict[str, Any]] = [
    {
        "name": "emagine_vector_search",
        "description": "Emagine KB document search",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "emagine_graph_search",
        "description": "Emagine KB graph / org relationships (NL-to-Cypher)",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "emagine_sql_search",
        "description": "Emagine KB tabular metrics (NL-to-SQL)",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "date_time",
        "description": "Current time",
        "parameters": {"type": "object", "properties": {}},
    },
]

QUESTIONS: list[dict[str, str]] = [
    {"cat": "normal", "q": "do you have some news of emagine"},
    {"cat": "normal", "q": "what is the current day and time?"},
    {"cat": "graph-1hop", "q": "Who is the CEO of emagine?"},
    {"cat": "graph-1hop", "q": "List the people working at emagine in Denmark."},
    {
        "cat": "graph-multihop",
        "q": "How would business be affected when Lars Bloch has left the company?",
    },
    {
        "cat": "graph-multihop",
        "q": "Who reports (directly or indirectly) to the CEO of emagine?",
    },
    {
        "cat": "graph-multihop",
        "q": "Which companies have employees that used to report to Lars Bloch?",
    },
]


def _run_one(client: httpx.Client, q: dict[str, str]) -> dict[str, Any]:
    corr = f"smoke-{uuid.uuid4()}"
    payload: dict[str, Any] = {
        "query": q["q"],
        "conversation_id": corr,
        "user_context": {
            "user_id": "smoke-test",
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
            headers={"X-Correlation-ID": corr, "X-User-ID": "smoke-test"},
            json=payload,
            timeout=120.0,
        )
        latency = (time.perf_counter() - t0) * 1000
        data = r.json() if r.status_code == 200 else {"status": r.status_code, "text": r.text}
    except Exception as exc:  # pragma: no cover
        latency = (time.perf_counter() - t0) * 1000
        data = {"error": repr(exc)}

    tool_names: list[str] = []
    rounds = 0
    confidence: str | None = None
    confidence_score: float | None = None
    grounding: str | None = None
    sources_count = 0
    status: Any = None
    if isinstance(data, dict):
        meta = data.get("metadata") or {}
        if isinstance(meta, dict):
            rounds = int(meta.get("tool_rounds") or 0)
            confidence = meta.get("confidence")
            raw_score = meta.get("confidence_score")
            confidence_score = float(raw_score) if isinstance(raw_score, (int, float)) else None
            grounding = meta.get("grounding")
            sources_count = int(meta.get("source_count") or 0)
        sources = data.get("sources") or []
        if sources:
            tool_names = sorted({s.get("source") for s in sources if isinstance(s, dict) and s.get("source")})
        status = data.get("status")

    answer = data.get("answer") if isinstance(data, dict) else None
    return {
        "category": q["cat"],
        "question": q["q"],
        "latency_ms": round(latency, 1),
        "tool_rounds": rounds,
        "sources_count": sources_count,
        "source_tools": tool_names,
        "confidence": confidence,
        "confidence_score": confidence_score,
        "grounding": grounding,
        "status": status,
        "answer_preview": (answer or "")[:320] if isinstance(answer, str) else answer,
        "correlation_id": corr,
    }


def main() -> None:
    results: list[dict[str, Any]] = []
    with httpx.Client() as client:
        for idx, q in enumerate(QUESTIONS, 1):
            print(f"[{idx}/{len(QUESTIONS)}] ({q['cat']}) {q['q']}")
            res = _run_one(client, q)
            results.append(res)
            print(
                "   -> "
                f"latency={res['latency_ms']} ms, "
                f"rounds={res['tool_rounds']}, "
                f"sources={res['sources_count']} from {res['source_tools']}, "
                f"confidence={res['confidence']} ({res['confidence_score']}), "
                f"grounding={res['grounding']}"
            )
            print(f"   answer: {res['answer_preview']}")
            print()

    out = "/tmp/lra_smoke_019.json"
    with open(out, "w") as f:
        json.dump(results, f, indent=2, default=str)
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()
