"""Spec 020 — ``InstanceMetadataStore.get_entity_vocabulary`` tests.

Covers the R-004 selection policy: union → dedupe (case-fold) →
cluster (trailing-s) → rank (optional usage stats) → truncate to
whitespace-token cap. Tests use a hand-built ``InstanceEntry`` so the
live AKB is not required.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from retrieval_agent.core.instance_metadata import InstanceMetadataStore


@pytest.fixture
def store() -> InstanceMetadataStore:
    """Fresh store per test with stubbed getter methods."""
    return InstanceMetadataStore()


def _stub_getters(
    store: InstanceMetadataStore,
    *,
    categories: list[str] | None = None,
    graph_labels: list[str] | None = None,
    sql_tables: list[str] | None = None,
    vector_categories: list[str] | None = None,
) -> None:
    """Replace the four source getters with deterministic fixtures."""
    store.get_categories = MagicMock(return_value=categories or [])  # type: ignore[method-assign]
    store.get_graph_labels = MagicMock(return_value=graph_labels or [])  # type: ignore[method-assign]
    store.get_sql_table_names = MagicMock(return_value=sql_tables or [])  # type: ignore[method-assign]
    store.get_vector_categories = MagicMock(return_value=vector_categories or [])  # type: ignore[method-assign]


class TestGetEntityVocabulary:
    """R-004 selection policy."""

    def test_empty_instance_returns_empty_list(self, store: InstanceMetadataStore) -> None:
        _stub_getters(store)
        assert store.get_entity_vocabulary("http://akb:8000") == []

    def test_cap_zero_returns_empty(self, store: InstanceMetadataStore) -> None:
        _stub_getters(store, categories=["contracts"])
        assert store.get_entity_vocabulary("http://akb:8000", cap=0) == []

    def test_negative_cap_returns_empty(self, store: InstanceMetadataStore) -> None:
        _stub_getters(store, categories=["contracts", "billing"])
        assert store.get_entity_vocabulary("http://akb:8000", cap=-5) == []

    def test_union_across_all_four_sources(self, store: InstanceMetadataStore) -> None:
        _stub_getters(
            store,
            categories=["billing"],
            graph_labels=["Person"],
            sql_tables=["rates_2025"],
            vector_categories=["policies"],
        )
        out = store.get_entity_vocabulary("http://akb:8000", cap=50)
        assert set(out) == {"billing", "Person", "rates_2025", "policies"}

    def test_casefold_dedup_keeps_first_spelling(self, store: InstanceMetadataStore) -> None:
        """``Contracts`` arriving first wins over a later ``contracts``."""
        _stub_getters(
            store,
            categories=["Contracts"],
            graph_labels=["contracts"],  # lowercase duplicate
        )
        out = store.get_entity_vocabulary("http://akb:8000", cap=50)
        assert out == ["Contracts"]

    def test_near_duplicate_cluster_strips_trailing_s(self, store: InstanceMetadataStore) -> None:
        """``contracts`` and ``contract`` collapse to first-seen."""
        _stub_getters(
            store,
            categories=["contracts"],
            graph_labels=["contract"],  # near-duplicate
            sql_tables=["Employees"],
            vector_categories=["employee"],  # near-duplicate
        )
        out = store.get_entity_vocabulary("http://akb:8000", cap=50)
        assert "contracts" in out
        assert "contract" not in out
        assert "Employees" in out
        assert "employee" not in out

    def test_usage_stats_ranks_hits_first(self, store: InstanceMetadataStore) -> None:
        """Higher-usage items come first; missing items rank last."""
        _stub_getters(
            store,
            categories=["alpha", "beta", "gamma", "delta"],
        )
        stats = {"gamma": 100, "alpha": 50}
        out = store.get_entity_vocabulary("http://akb:8000", cap=50, usage_stats=stats)
        # gamma first, alpha second, then beta/delta in insertion order
        assert out[0] == "gamma"
        assert out[1] == "alpha"
        assert out[2:] == ["beta", "delta"]

    def test_usage_stats_casefold_match(self, store: InstanceMetadataStore) -> None:
        """Stats lookups are case-insensitive."""
        _stub_getters(store, categories=["Alpha", "Beta"])
        stats = {"alpha": 100}
        out = store.get_entity_vocabulary("http://akb:8000", cap=50, usage_stats=stats)
        assert out[0] == "Alpha"

    def test_truncation_by_whitespace_token_count(self, store: InstanceMetadataStore) -> None:
        """Multi-word items consume more of the cap than single words."""
        _stub_getters(
            store,
            categories=[
                "contracts",  # 1 token
                "bid documents",  # 2 tokens
                "quarterly revenue",  # 2 tokens
                "clients",  # 1 token
            ],
        )
        out = store.get_entity_vocabulary("http://akb:8000", cap=4)
        # contracts(1) + bid documents(2) + quarterly revenue(2) = 5 > 4, stops
        # Expected: ["contracts", "bid documents"] (1+2=3), then clients(1)=4
        # Actually since the loop is greedy: contracts(1), bid documents(3),
        # quarterly revenue(3+2=5 > 4, break). So ["contracts", "bid documents"].
        assert out == ["contracts", "bid documents"]

    def test_truncation_exact_fit_at_cap(self, store: InstanceMetadataStore) -> None:
        """When the next item exactly fills the remaining cap, include it."""
        _stub_getters(store, categories=["a", "b", "c"])
        out = store.get_entity_vocabulary("http://akb:8000", cap=3)
        assert out == ["a", "b", "c"]

    def test_empty_and_whitespace_items_are_dropped(self, store: InstanceMetadataStore) -> None:
        _stub_getters(
            store,
            categories=["contracts", "", "   "],
            graph_labels=["Person"],
        )
        out = store.get_entity_vocabulary("http://akb:8000", cap=50)
        assert out == ["contracts", "Person"]
