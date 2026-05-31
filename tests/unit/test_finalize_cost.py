"""Cost aggregation at finalize — Thinky usage + LRA per-node entries.

Pins the two halves of ``ExecutionMeta.total_cost_usd``:

* Thinky skill calls ship exact cost in the ``usage`` field of the JSON
  envelope ``factory._serialise_action_result`` produces. Finalize parses
  those out of ToolMessages via ``_aggregate_thinky_usage`` and sums.
* LRA's own LLM calls (gate / agent / direct_response / judge) emit
  per-invocation entries via ``compute_llm_cost`` from
  ``graph/cost_tracking.py``. ``compute_llm_cost`` accepts an optional
  ``ai_msg`` AIMessage and, when supplied, reads the real model from
  ``response_metadata`` and applies the Anthropic prompt-cache discount
  via ``litellm.cost_calculator.cost_per_token``. Finalize derives
  ``lra_cost_usd`` by summing these entries (filtered to
  ``origin='lra'``), eliminating the historical divergence between the
  AIMessage-loop value and ``cost_records`` aggregates.
"""

from __future__ import annotations

import json

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from retrieval_agent.graph.cost_tracking import compute_llm_cost
from retrieval_agent.graph.nodes.finalize import _aggregate_thinky_usage


class TestAggregateThinkyUsage:
    def test_sums_cost_iterations_and_reasoning_across_thinky_tool_messages(self) -> None:
        messages = [
            HumanMessage(content="make me a deck"),
            AIMessage(content="working on it", tool_calls=[]),
            ToolMessage(
                content=json.dumps(
                    {
                        "status": "success",
                        "source": "thinky_actions",
                        "usage": {
                            "total_cost_usd": 0.0300,
                            "iterations": 3,
                            "reasoning_tokens": 450,
                        },
                    }
                ),
                tool_call_id="call_1",
                name="powerpoint-deck",
            ),
            ToolMessage(
                content=json.dumps(
                    {
                        "status": "success",
                        "source": "thinky_actions",
                        "usage": {
                            "total_cost_usd": 0.0075,
                            "iterations": 2,
                            "reasoning_tokens": 120,
                        },
                    }
                ),
                tool_call_id="call_2",
                name="html-presentation",
            ),
        ]
        cost, iterations, reasoning = _aggregate_thinky_usage(messages)
        assert abs(cost - 0.0375) < 1e-9
        assert iterations == 5
        assert reasoning == 570

    def test_ignores_non_thinky_tool_messages(self) -> None:
        """Native AKB tools (vector / sql / graph) don't ship a usage field
        and aren't tagged ``source: thinky_actions`` — must be skipped silently.
        """
        messages = [
            ToolMessage(
                content="[1] ID: doc_42 Score: 0.87 Source: weaviate",
                tool_call_id="call_vec",
                name="emagine_vector_search",
            ),
            ToolMessage(
                content=json.dumps(
                    {
                        "status": "success",
                        "source": "thinky_actions",
                        "usage": {"total_cost_usd": 0.01},
                    }
                ),
                tool_call_id="call_skill",
                name="powerpoint-deck",
            ),
        ]
        cost, iterations, reasoning = _aggregate_thinky_usage(messages)
        assert cost == 0.01
        assert iterations == 0  # only one thinky call, with no iterations field
        assert reasoning == 0

    def test_malformed_thinky_envelope_does_not_crash(self) -> None:
        """A thinky tool_result with broken JSON / missing ``usage`` contributes
        zero without raising — robustness against upstream shape drift.
        """
        messages = [
            ToolMessage(
                content="not json at all",
                tool_call_id="c1",
                name="powerpoint-deck",
            ),
            ToolMessage(
                content=json.dumps({"source": "thinky_actions"}),  # no usage
                tool_call_id="c2",
                name="powerpoint-deck",
            ),
        ]
        cost, iterations, reasoning = _aggregate_thinky_usage(messages)
        assert cost == 0.0
        assert iterations == 0
        assert reasoning == 0


class TestComputeLlmCostAiMsgPath:
    """Cost-aware LRA cost computation via ``compute_llm_cost(ai_msg=...)``.

    Replaces the legacy ``_lra_msg_cost_usd`` helper from before spec 022
    unification — same semantics (cache-aware, reads
    ``response_metadata.model``) but now exposed as the single project-wide
    cost calculator used by every LRA node (gate / agent / direct_response /
    judge) when stamping ``_cost_entries``.
    """

    def test_computes_cost_from_tokens_and_model(self) -> None:
        msg = AIMessage(
            content="ok",
            usage_metadata={"input_tokens": 1000, "output_tokens": 100, "total_tokens": 1100},
            response_metadata={"model": "anthropic/claude-sonnet-4-6"},
        )
        # Caller passes any model — ai_msg.response_metadata wins for the
        # actual computation. Pass a deliberately wrong model to verify.
        cost, src = compute_llm_cost("placeholder/ignored", 1000, 100, ai_msg=msg)
        # Sonnet 4.6: $3/M input + $15/M output → $0.003 + $0.0015 = $0.0045.
        assert abs(cost - 0.0045) < 1e-6
        assert src == "computed"

    def test_applies_cache_discount_when_input_token_details_present(self) -> None:
        """langchain-litellm ≥ 0.6.4 surfaces cache tokens on
        ``usage_metadata.input_token_details`` — we pass them through to
        LiteLLM's per-provider cost math so cached reads get the 90% discount.
        """
        msg = AIMessage(
            content="ok",
            usage_metadata={
                "input_tokens": 10_000,
                "output_tokens": 500,
                "total_tokens": 10_500,
                "input_token_details": {"cache_read": 3_000, "cache_creation": 5_000},
            },
            response_metadata={"model": "anthropic/claude-sonnet-4-6"},
        )
        cost_cached, _ = compute_llm_cost("anthropic/claude-sonnet-4-6", 10_000, 500, ai_msg=msg)

        msg_nocache = AIMessage(
            content="ok",
            usage_metadata={
                "input_tokens": 10_000,
                "output_tokens": 500,
                "total_tokens": 10_500,
            },
            response_metadata={"model": "anthropic/claude-sonnet-4-6"},
        )
        cost_nocache, _ = compute_llm_cost(
            "anthropic/claude-sonnet-4-6", 10_000, 500, ai_msg=msg_nocache
        )

        # Sonnet cache-read rate is 10× cheaper than input + creation has a
        # premium; net savings for this shape is ~$0.004 on a $0.037 baseline.
        assert cost_cached < cost_nocache
        assert abs(cost_nocache - cost_cached - 0.00435) < 1e-4

    def test_falls_back_to_explicit_model_when_response_metadata_missing(self) -> None:
        """When ``ai_msg.response_metadata`` lacks a ``model``/``model_name``
        key, the helper falls back to the explicit ``model`` argument (not
        zero — keeps cost flowing for non-LangChain call paths)."""
        msg = AIMessage(content="ok", response_metadata={})
        cost, src = compute_llm_cost("anthropic/claude-sonnet-4-6", 1000, 100, ai_msg=msg)
        assert abs(cost - 0.0045) < 1e-6
        assert src == "computed"

    def test_returns_zero_for_empty_tokens(self) -> None:
        msg = AIMessage(content="", response_metadata={"model": "anthropic/claude-sonnet-4-6"})
        cost, src = compute_llm_cost("anthropic/claude-sonnet-4-6", 0, 0, ai_msg=msg)
        assert cost == 0.0
        assert src == "computed"

    def test_unknown_model_returns_zero_fallback(self) -> None:
        """Registry miss on custom model names mustn't break cost
        aggregation — caller keeps running, the entry is recorded with
        ``cost_source='zero_fallback'`` and ``cost_usd=0``.
        """
        msg = AIMessage(content="ok", response_metadata={"model": "fake-provider/unknown-model"})
        cost, src = compute_llm_cost("fake-provider/unknown-model", 100, 10, ai_msg=msg)
        assert cost == 0.0
        assert src == "zero_fallback"
