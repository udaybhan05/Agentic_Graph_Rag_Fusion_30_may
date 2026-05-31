"""Per-invocation cost calculation and budget resolution helpers.

Used by graph nodes (gate, agent, direct_response, judge) to compute USD
cost from LLM token usage, and by the budget status endpoint to resolve
role-based budget limits.
"""

from __future__ import annotations

import contextvars
import time
from typing import Any

import structlog

logger = structlog.get_logger()

# Contextvar for collecting tool-emitted cost entries during a single
# tool_node batch.  Set by tool_node before execution, read after.
_tool_cost_entries: contextvars.ContextVar[list[dict[str, Any]] | None] = contextvars.ContextVar(
    "tool_cost_entries", default=None
)


def start_tool_cost_collection() -> list[dict[str, Any]]:
    """Begin collecting tool cost entries for the current async context."""
    entries: list[dict[str, Any]] = []
    _tool_cost_entries.set(entries)
    return entries


def stop_tool_cost_collection() -> list[dict[str, Any]]:
    """Stop collecting and return accumulated entries."""
    entries = _tool_cost_entries.get(None) or []
    _tool_cost_entries.set(None)
    return entries


def collect_tool_cost_entry(entry: dict[str, Any]) -> None:
    """Append a cost entry from within a tool invocation."""
    entries = _tool_cost_entries.get(None)
    if entries is not None:
        entries.append(entry)


def _lookup_token_rates(
    model_cost: dict[str, Any],
    model: str,
) -> tuple[float, float]:
    """Look up per-token input/output rates from LiteLLM's pricing dict.

    Tries the model string as-is, then the bare name after stripping a
    ``provider/`` prefix (e.g. ``vertex_ai/gemini-2.5-flash`` →
    ``gemini-2.5-flash``). Returns ``(0.0, 0.0)`` when no match is found.
    """
    candidates = [model]
    if "/" in model:
        candidates.append(model.split("/", 1)[1])
    for m in candidates:
        info = model_cost.get(m)
        if info and (
            info.get("input_cost_per_token", 0) > 0 or info.get("output_cost_per_token", 0) > 0
        ):
            return float(info["input_cost_per_token"]), float(info["output_cost_per_token"])
    return 0.0, 0.0


def compute_llm_cost(
    model: str,
    input_tokens: int,
    output_tokens: int,
    *,
    ai_msg: Any | None = None,
) -> tuple[float, str]:
    """Compute USD cost for an LLM invocation.

    When ``ai_msg`` (a LangChain ``AIMessage``) is supplied, this helper
    upgrades the computation in two ways aligned with how the upstream
    finalize-side ``_lra_msg_cost_usd`` worked on main:

    * **Real model from response** — reads ``response_metadata["model"]``
      (or ``model_name``) so a provider-side model swap (e.g. Vertex AI
      pinning a date-versioned alias) is reflected in ``cost_records``,
      not the model the caller asked for.
    * **Anthropic prompt-cache discount** — pulls
      ``usage_metadata["input_token_details"]["cache_read"]`` /
      ``["cache_creation"]`` (surfaced by ``langchain-litellm`` ≥ 0.6.4)
      and routes them through ``litellm.cost_calculator.cost_per_token``
      so cached input tokens are billed at ~10% of base. Without this
      we systematically overestimated cost on cache-hit turns.

    Without ``ai_msg`` the helper still computes a fair base-rate cost —
    used by the Perplexity fallback path (when the API didn't ship a
    ``cost`` field) and by the gate node (which goes through Instructor
    and doesn't expose an AIMessage).

    Returns:
        (cost_usd, cost_source) where ``cost_source`` is ``"computed"`` on
        success or ``"zero_fallback"`` when the model is unknown or an
        error occurs.
    """
    cache_creation = 0
    cache_read = 0
    if ai_msg is not None:
        # Source of truth: the actual model that responded, not the
        # model the caller asked for. ``response_metadata`` is what
        # the provider returned; ``model_name`` is the LangChain
        # convention, ``model`` is the LiteLLM convention.
        meta = getattr(ai_msg, "response_metadata", None) or {}
        actual_model = meta.get("model") or meta.get("model_name")
        if actual_model:
            model = str(actual_model)
        usage = getattr(ai_msg, "usage_metadata", None) or {}
        details = usage.get("input_token_details") or {}
        cache_creation = int(details.get("cache_creation") or 0)
        cache_read = int(details.get("cache_read") or 0)

    if input_tokens == 0 and output_tokens == 0:
        return 0.0, "computed"

    try:
        from litellm.cost_calculator import cost_per_token

        input_cost, output_cost = cost_per_token(
            model=model,
            prompt_tokens=input_tokens,
            completion_tokens=output_tokens,
            cache_creation_input_tokens=cache_creation,
            cache_read_input_tokens=cache_read,
        )
        cost = float(input_cost) + float(output_cost)
        if cost == 0.0 and (input_tokens > 0 or output_tokens > 0):
            logger.warning(
                "cost_zero_rate",
                model=model,
                input_tokens=input_tokens,
                hint="model not in LiteLLM pricing DB",
            )
            return 0.0, "zero_fallback"
        return cost, "computed"
    except Exception as exc:
        logger.warning(
            "cost_computation_failed",
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            error=str(exc)[:200],
        )
        return 0.0, "zero_fallback"


def infer_provider(model: str) -> str:
    """Infer LLM provider from a LiteLLM model string.

    Handles prefixed models (``vertex_ai/gemini-2.5-flash`` → ``vertex_ai``)
    and common bare model names (``o4-mini`` → ``openai``,
    ``claude-opus-4-6`` → ``anthropic``).
    """
    if "/" in model:
        return model.split("/")[0]
    lower = model.lower()
    if lower.startswith(("gpt-", "o1-", "o3-", "o4-")):
        return "openai"
    if lower.startswith("claude-"):
        return "anthropic"
    return "unknown"


def build_cost_entry(
    *,
    provider: str,
    model: str,
    node_name: str,
    input_tokens: int | None = 0,
    output_tokens: int | None = 0,
    cost_usd: float = 0.0,
    cost_source: str = "computed",
    tool_name: str | None = None,
    operation: str | None = None,
    origin: str = "lra",
) -> dict[str, Any]:
    """Build a CostEntry dict for accumulation in graph state.

    Args:
        origin: ``"lra"`` for costs incurred by LRA's own LLM calls,
            ``"akb"`` for costs reported by AKB in its API responses.
        operation: Sub-operation within a tool (e.g. ``"reranking"``,
            ``"sql_generation"``). Populated from AKB ``usage.entries``.
        input_tokens: ``None`` means "unknown" (AKB reranker case);
            ``0`` means "no tokens used". Both are valid.
    """
    return {
        "provider": provider,
        "model": model,
        "node_name": node_name,
        "tool_name": tool_name,
        "operation": operation,
        "origin": origin,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cost_usd": cost_usd,
        "cost_source": cost_source,
        # Spec 022 multi-turn fix: ``_cost_entries`` uses an
        # append-only reducer, so on a multi-turn checkpointed thread
        # entries from prior turns persist into the current turn's
        # state. We stamp each entry with ``time.monotonic()`` at
        # creation; ``finalize_node`` filters by
        # ``state["_graph_start_time"]`` to scope to the current turn
        # only. Without this, ``total_cost_usd`` on turn N reports
        # cumulative cost across turns 1..N (and ``cost_records``
        # double-persists prior-turn entries under the new correlation_id).
        "created_at": time.monotonic(),
    }


def capture_akb_usage(
    payload: Any,
    *,
    tool_name: str,
    fallback_provider: str = "akb-inference",
) -> int:
    """Read AKB's ``usage`` block from a response and emit cost entries.

    AKB exposes per-request cost data on every retrieval response under a
    top-level ``usage`` field of shape::

        {
          "total_cost_usd": 0.0,
          "is_complete": true,
          "entries": [
            {
              "provider": "google" | "akb-inference" | ...,
              "model": "gemini-2.5-flash" | "BAAI/bge-reranker-base" | ...,
              "operation": "reranking" | "sql_generation" | ...,
              "input_tokens": 1234 | null,
              "output_tokens": 56   | null,
              "cost_usd": 0.000123
            }
          ]
        }

    Each entry becomes one cost line item with ``origin="akb"``. When
    ``entries`` is missing/empty but ``total_cost_usd > 0``, a single
    aggregate entry is emitted. When the entire usage block is missing
    or zero, nothing is recorded.

    Args:
        payload: Parsed JSON body from an AKB endpoint (any retrieval call).
        tool_name: The LRA-side tool name that issued the AKB call (e.g.
            ``"domain_search"``, ``"sql_search"``, ``"graph_search"``,
            ``"personal_rag"``).
        fallback_provider: Provider value used when an entry omits its
            own ``provider`` field. Defaults to ``"akb-inference"`` per
            spec 022 §5.

    Returns:
        Number of cost entries emitted (useful for logging / tests).
    """
    if not isinstance(payload, dict):
        return 0
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return 0

    is_complete = usage.get("is_complete", True)
    cost_source = "api_response" if is_complete else "api_response_partial"

    entries = usage.get("entries") or []
    emitted = 0

    aggregate_cost = 0.0
    aggregate_models: list[str] = []
    aggregate_operations: list[str] = []

    if isinstance(entries, list) and entries:
        for raw in entries:
            if not isinstance(raw, dict):
                continue
            try:
                cost_usd = float(raw.get("cost_usd", 0.0) or 0.0)
            except (TypeError, ValueError):
                cost_usd = 0.0
            collect_tool_cost_entry(
                build_cost_entry(
                    provider=str(raw.get("provider") or fallback_provider),
                    model=str(raw.get("model") or ""),
                    node_name="tool",
                    tool_name=tool_name,
                    operation=raw.get("operation"),
                    origin="akb",
                    input_tokens=raw.get("input_tokens"),
                    output_tokens=raw.get("output_tokens"),
                    cost_usd=cost_usd,
                    cost_source=cost_source,
                )
            )
            aggregate_cost += cost_usd
            if raw.get("model"):
                aggregate_models.append(str(raw["model"]))
            if raw.get("operation"):
                aggregate_operations.append(str(raw["operation"]))
            emitted += 1
    else:
        try:
            total_cost = float(usage.get("total_cost_usd", 0.0) or 0.0)
        except (TypeError, ValueError):
            total_cost = 0.0
        if total_cost > 0:
            collect_tool_cost_entry(
                build_cost_entry(
                    provider=fallback_provider,
                    model="",
                    node_name="tool",
                    tool_name=tool_name,
                    operation=None,
                    origin="akb",
                    input_tokens=None,
                    output_tokens=None,
                    cost_usd=total_cost,
                    cost_source=cost_source,
                )
            )
            aggregate_cost += total_cost
            emitted += 1

    # Spec 022 Phoenix follow-up — annotate the active LangChain tool span
    # with the aggregate cost so the UI can sort/filter individual tool
    # spans by cost. Only meaningful if at least one entry was captured.
    if emitted > 0:
        attach_tool_cost_to_current_span(
            tool_name=tool_name,
            cost_usd=aggregate_cost,
            cost_source=cost_source,
            model=",".join(sorted(set(aggregate_models)))[:128],
            operation=",".join(sorted(set(aggregate_operations)))[:64] or None,
        )
    return emitted


# ---------------------------------------------------------------------------
# Cost-tier classification (spec 022 follow-up — Phoenix observability)
# ---------------------------------------------------------------------------
# Static thresholds chosen to align with typical LRA turn costs observed
# in cost_records:
#   < $0.01   → "cheap"            (greeting / tools-off direct_response)
#   < $0.10   → "normal"           (gate + agent + 1 cheap tool, no judge)
#   < $1.00   → "expensive"        (gate + agent + perplexity_ask + judge)
#   ≥ $1.00   → "very_expensive"   (perplexity_research; deep multi-tool)
#
# Emitted as a Phoenix span attribute on the ``finalize`` span so the UI
# can chart the distribution per time bucket without a Postgres roundtrip.
# Tune the breakpoints by editing this dict; YAML overrides intentionally
# omitted — these are categorisation labels, not operational knobs that
# need per-environment tuning.
COST_TIER_THRESHOLDS_USD: dict[str, float] = {
    "cheap": 0.01,
    "normal": 0.10,
    "expensive": 1.00,
}


def attach_tool_cost_to_current_span(
    *,
    tool_name: str,
    cost_usd: float,
    cost_source: str,
    model: str = "",
    operation: str | None = None,
) -> None:
    """Stamp ``tool.cost_usd`` (and friends) on the active LangChain tool span.

    Per-tool span attributes give Phoenix UI a per-call cost figure
    (versus the aggregate on the ``finalize`` span). Lets ops sort/filter
    individual tool spans by cost — e.g. "show me the most expensive
    perplexity_research calls this week".

    Attributes are written under ``retrieval_agent.tool.*`` (matching the
    project's existing namespace prefix from ``add_node_attributes``):
        retrieval_agent.tool.cost_usd            (float)
        retrieval_agent.tool.cost_source         (api_response | computed | …)
        retrieval_agent.tool.model               (model id, when known)
        retrieval_agent.tool.operation           (AKB sub-operation, when known)

    Defensive: never raises. If no LangChain span is active (e.g. tool
    invoked outside the graph), it's a no-op.
    """
    try:
        from ..observability.attributes import add_node_attributes

        attrs: dict[str, Any] = {
            "tool.cost_usd": float(cost_usd),
            "tool.cost_source": cost_source,
            "tool.tool_name": tool_name,
        }
        if model:
            attrs["tool.model"] = model
        if operation:
            attrs["tool.operation"] = operation
        add_node_attributes("tool", **attrs)
    except Exception:  # noqa: BLE001 — span attrs must never break tools
        logger.debug("tool_cost_attr_attach_failed", exc_info=True)


def classify_cost_tier(total_cost_usd: float) -> str:
    """Return a coarse spend tier for a per-request total.

    Returns one of ``"cheap" | "normal" | "expensive" | "very_expensive"``.
    Negative inputs (shouldn't happen, but defensively) classify as
    ``"cheap"`` so we never emit an unknown tier.
    """
    cost = max(0.0, float(total_cost_usd or 0.0))
    if cost < COST_TIER_THRESHOLDS_USD["cheap"]:
        return "cheap"
    if cost < COST_TIER_THRESHOLDS_USD["normal"]:
        return "normal"
    if cost < COST_TIER_THRESHOLDS_USD["expensive"]:
        return "expensive"
    return "very_expensive"


def resolve_budget_for_role(role: str) -> float | None:
    """Look up the monthly budget limit for a role.

    Returns:
        Monthly limit in USD, or ``None`` for unlimited.
        Falls back to ``default_monthly_limit_usd`` when the role is not
        explicitly configured.
    """
    from ..core.config import get_budgets_config

    cfg = get_budgets_config()
    role_cfg = cfg.roles.get(role)
    if role_cfg is not None:
        return role_cfg.monthly_limit_usd
    return cfg.default_monthly_limit_usd
