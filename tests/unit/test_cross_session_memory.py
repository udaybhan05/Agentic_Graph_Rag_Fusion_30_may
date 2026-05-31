"""Unit tests for cross-session memory helpers."""

import time
from unittest.mock import patch

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.store.memory import InMemoryStore

from retrieval_agent.graph.cross_session_memory import (
    UserMemory,
    _item_value_to_dict,
    extract_preference_signals,
    format_memory_for_prompt,
    infer_profile_updates,
    read_user_memory,
    resolve_runtime_store,
    write_user_memory,
)
from retrieval_agent.graph.nodes.finalize import finalize_node
from retrieval_agent.graph.store import resolve_store_backend


@pytest.mark.asyncio
async def test_read_user_memory_returns_defaults_when_empty() -> None:
    store = InMemoryStore()
    memory = await read_user_memory(store, "user-1")
    assert isinstance(memory, UserMemory)
    assert memory.preferences.currency == ""
    assert memory.profile.department == ""


@pytest.mark.asyncio
async def test_write_then_read_user_memory_round_trip() -> None:
    store = InMemoryStore()
    await write_user_memory(
        store,
        "user-1",
        {"preferences": {"currency": "EUR", "response_format": "bullet_points"}},
    )
    memory = await read_user_memory(store, "user-1")
    assert memory.preferences.currency == "EUR"
    assert memory.preferences.response_format == "bullet_points"


@pytest.mark.asyncio
async def test_write_user_memory_reset_all_clears_values() -> None:
    store = InMemoryStore()
    await write_user_memory(store, "user-1", {"preferences": {"currency": "EUR"}})
    await write_user_memory(store, "user-1", {"_reset_all": True})

    memory = await read_user_memory(store, "user-1")
    assert memory.preferences.currency == ""
    assert memory.profile.primary_domain == ""


def test_extract_preference_signals_currency_and_format() -> None:
    messages = [HumanMessage(content="Please show me rates in EUR and use bullet points.")]
    updates = extract_preference_signals(messages)
    assert updates["preferences"]["currency"] == "EUR"
    assert updates["preferences"]["response_format"] == "bullet_points"


def test_extract_preference_signals_ignores_passive_mentions() -> None:
    messages = [HumanMessage(content="The report shows rates in EUR for last year.")]
    updates = extract_preference_signals(messages)
    assert updates == {}


def test_extract_preference_signals_forget_all() -> None:
    messages = [HumanMessage(content="Please forget my preferences.")]
    updates = extract_preference_signals(messages)
    assert updates == {"_reset_all": True}


def test_infer_profile_updates_from_user_context() -> None:
    updates = infer_profile_updates({"department": "denmark_sales", "role": "head_of_sales"})
    assert updates["department"] == "denmark_sales"
    assert updates["primary_domain"] == "denmark_sales"
    assert updates["role_context"] == "head_of_sales"


def test_format_memory_for_prompt_empty_returns_blank() -> None:
    assert format_memory_for_prompt(UserMemory()) == ""


def test_format_memory_for_prompt_includes_fields_and_hint() -> None:
    memory = UserMemory.model_validate(
        {
            "preferences": {
                "currency": "EUR",
                "response_format": "bullet_points",
                "verbosity": "concise",
            },
            "profile": {"primary_domain": "denmark_operations"},
        }
    )
    block = format_memory_for_prompt(memory)
    assert "<user_profile>" in block
    assert "Preferred currency: EUR" in block
    assert "Response format: concise bullet points" in block
    assert "forget my preferences" in block


# ---------------------------------------------------------------------------
# Guard clause tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_read_user_memory_returns_defaults_on_none_store() -> None:
    memory = await read_user_memory(None, "user-1")
    assert memory == UserMemory()


@pytest.mark.asyncio
async def test_read_user_memory_returns_defaults_on_empty_user_id() -> None:
    store = InMemoryStore()
    memory = await read_user_memory(store, "")
    assert memory == UserMemory()


@pytest.mark.asyncio
async def test_write_user_memory_noop_on_empty_updates() -> None:
    """write_user_memory should silently return when updates is empty."""
    store = InMemoryStore()
    await write_user_memory(store, "user-1", {"preferences": {"currency": "GBP"}})
    await write_user_memory(store, "user-1", {})
    memory = await read_user_memory(store, "user-1")
    assert memory.preferences.currency == "GBP"


# ---------------------------------------------------------------------------
# _reset_fields (per-field forget)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_write_user_memory_reset_single_field() -> None:
    store = InMemoryStore()
    await write_user_memory(
        store, "user-1", {"preferences": {"currency": "EUR", "verbosity": "concise"}}
    )
    await write_user_memory(store, "user-1", {"_reset_fields": ["currency"]})

    memory = await read_user_memory(store, "user-1")
    assert memory.preferences.currency == ""
    assert memory.preferences.verbosity == "concise"


def test_extract_preference_signals_forget_single_field() -> None:
    msgs = [HumanMessage(content="forget my currency preference")]
    updates = extract_preference_signals(msgs)
    assert updates == {"_reset_fields": ["currency"]}


def test_extract_preference_signals_reset_format() -> None:
    msgs = [HumanMessage(content="reset my format")]
    updates = extract_preference_signals(msgs)
    assert updates == {"_reset_fields": ["response_format"]}


# ---------------------------------------------------------------------------
# _item_value_to_dict edge cases
# ---------------------------------------------------------------------------


def test_item_value_to_dict_none_returns_empty() -> None:
    assert _item_value_to_dict(None) == {}


def test_item_value_to_dict_plain_dict() -> None:
    assert _item_value_to_dict({"currency": "EUR"}) == {"currency": "EUR"}


def test_item_value_to_dict_nested_value_key() -> None:
    assert _item_value_to_dict({"value": {"currency": "SEK"}}) == {"currency": "SEK"}


def test_item_value_to_dict_item_with_value_attr() -> None:
    class FakeItem:
        value = {"foo": "bar"}

    assert _item_value_to_dict(FakeItem()) == {"foo": "bar"}


# ---------------------------------------------------------------------------
# resolve_runtime_store
# ---------------------------------------------------------------------------


def test_resolve_runtime_store_prefers_injected() -> None:
    injected = InMemoryStore()
    result = resolve_runtime_store({}, injected)
    assert result is injected


def test_resolve_runtime_store_falls_back_to_pregel_runtime() -> None:
    class FakeRuntime:
        store = "runtime_store_sentinel"

    config = {"configurable": {"__pregel_runtime": FakeRuntime()}}
    result = resolve_runtime_store(config, None)
    assert result == "runtime_store_sentinel"


def test_resolve_runtime_store_returns_none_when_nothing() -> None:
    assert resolve_runtime_store({}, None) is None


# ---------------------------------------------------------------------------
# format_memory_for_prompt edge cases
# ---------------------------------------------------------------------------


def test_format_memory_for_prompt_no_forget_hint() -> None:
    memory = UserMemory.model_validate({"preferences": {"currency": "DKK"}})
    block = format_memory_for_prompt(memory, forget_hint_enabled=False)
    assert "forget my preferences" not in block
    assert "Preferred currency: DKK" in block


def test_format_memory_for_prompt_respects_max_preferences() -> None:
    memory = UserMemory.model_validate(
        {
            "preferences": {
                "currency": "EUR",
                "response_format": "tables",
                "verbosity": "detailed",
                "language": "danish",
            },
            "profile": {
                "primary_domain": "sales",
                "department": "dk_sales",
                "role_context": "head_of_sales",
            },
        }
    )
    block = format_memory_for_prompt(memory, max_preferences=3)
    line_count = block.count("\n- ")
    assert line_count == 3


# ---------------------------------------------------------------------------
# resolve_store_backend
# ---------------------------------------------------------------------------


def test_resolve_store_backend_explicit_memory() -> None:
    assert resolve_store_backend(configured_backend="memory", checkpointer_backend="postgres") == "memory"


def test_resolve_store_backend_explicit_postgres() -> None:
    assert resolve_store_backend(configured_backend="postgres", checkpointer_backend="memory") == "postgres"


def test_resolve_store_backend_follows_checkpointer() -> None:
    assert resolve_store_backend(configured_backend="", checkpointer_backend="postgres") == "postgres"


def test_resolve_store_backend_sqlite_fallback() -> None:
    assert resolve_store_backend(configured_backend="", checkpointer_backend="sqlite") == "memory"


def test_resolve_store_backend_invalid_raises() -> None:
    from retrieval_agent.graph.store import StoreError

    with pytest.raises(StoreError):
        resolve_store_backend(configured_backend="redis", checkpointer_backend="memory")


# ---------------------------------------------------------------------------
# infer_profile_updates edge cases
# ---------------------------------------------------------------------------


def test_infer_profile_updates_empty_context() -> None:
    assert infer_profile_updates({}) == {}


def test_infer_profile_updates_whitespace_only() -> None:
    assert infer_profile_updates({"department": "  ", "role": ""}) == {}


# ---------------------------------------------------------------------------
# extract_preference_signals edge cases
# ---------------------------------------------------------------------------


def test_extract_preference_signals_empty_messages() -> None:
    assert extract_preference_signals([]) == {}


def test_extract_preference_signals_ai_only_messages() -> None:
    assert extract_preference_signals([AIMessage(content="Hello there")]) == {}


def test_extract_preference_signals_language() -> None:
    msgs = [HumanMessage(content="respond in danish")]
    updates = extract_preference_signals(msgs)
    assert updates["preferences"]["language"] == "danish"


def test_extract_preference_signals_verbosity() -> None:
    msgs = [HumanMessage(content="be concise please")]
    updates = extract_preference_signals(msgs)
    assert updates["preferences"]["verbosity"] == "concise"


def test_extract_preference_signals_multiple_formats() -> None:
    msgs = [HumanMessage(content="use tables and be detailed")]
    updates = extract_preference_signals(msgs)
    assert updates["preferences"]["response_format"] == "tables"
    assert updates["preferences"]["verbosity"] == "detailed"


# ---------------------------------------------------------------------------
# Idempotent write (no-op when value unchanged)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_write_user_memory_idempotent_no_duplicate_write() -> None:
    store = InMemoryStore()
    await write_user_memory(store, "user-1", {"preferences": {"currency": "EUR"}})
    mem_before = await read_user_memory(store, "user-1")
    ts_before = mem_before.preferences.updated_at

    await write_user_memory(store, "user-1", {"preferences": {"currency": "EUR"}})
    mem_after = await read_user_memory(store, "user-1")
    assert mem_after.preferences.updated_at == ts_before


# ---------------------------------------------------------------------------
# Integration: finalize_node
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_finalize_node_persists_cross_session_preferences() -> None:
    store = InMemoryStore()
    state = {
        "messages": [
            HumanMessage(content="Please show all rates in EUR."),
            AIMessage(
                content="Sure, here are rates in EUR.",
                usage_metadata={"input_tokens": 10, "output_tokens": 6, "total_tokens": 16},
            ),
        ],
        "errors": [],
        "tool_rounds": 0,
        "tool_output_metas": [],
        "user_context": {"user_id": "user-abc", "department": "denmark_sales"},
        "_graph_start_time": time.monotonic() - 0.2,
        "_tool_latency_ms": 20,
    }

    with patch("retrieval_agent.graph.nodes.finalize.add_node_attributes"):
        result = await finalize_node(state, config={}, store=store)

    memory = await read_user_memory(store, "user-abc")
    assert result["execution_meta"]["template_id"] == ""
    assert memory.preferences.currency == "EUR"
    assert memory.profile.department == "denmark_sales"
