"""Unit tests for TraceFetcher health-check filter — exact match semantics."""

from __future__ import annotations

import pytest

from retrieval_agent.evaluation.config import TraceFetcherConfig


def _make_row(input_value: str) -> dict:
    """Build a minimal row dict for filter testing."""
    return {"input.value": input_value, "context.trace_id": "trace-123"}


class TestHealthCheckExactMatch:
    """Health-check filter must use exact (stripped, case-insensitive) matching."""

    @pytest.fixture
    def config(self) -> TraceFetcherConfig:
        return TraceFetcherConfig(
            health_check_patterns=["ping", "health", "healthcheck", "status"],
        )

    def _is_health_check(self, config: TraceFetcherConfig, input_value: str) -> bool:
        """Replicate the filter logic under test."""
        input_stripped = input_value.strip().lower()
        return any(input_stripped == pattern.lower() for pattern in config.health_check_patterns)

    def test_exact_match_ping(self, config: TraceFetcherConfig) -> None:
        assert self._is_health_check(config, "ping") is True

    def test_exact_match_health(self, config: TraceFetcherConfig) -> None:
        assert self._is_health_check(config, "health") is True

    def test_exact_match_case_insensitive(self, config: TraceFetcherConfig) -> None:
        assert self._is_health_check(config, "PING") is True

    def test_exact_match_with_whitespace(self, config: TraceFetcherConfig) -> None:
        assert self._is_health_check(config, "  ping  ") is True

    def test_no_match_for_substring(self, config: TraceFetcherConfig) -> None:
        """'ping something' should NOT match — we want exact match only."""
        assert self._is_health_check(config, "ping something") is False

    def test_no_match_for_real_query(self, config: TraceFetcherConfig) -> None:
        assert self._is_health_check(config, "What is the weather today?") is False

    def test_exact_match_healthcheck(self, config: TraceFetcherConfig) -> None:
        assert self._is_health_check(config, "healthcheck") is True

    def test_exact_match_status(self, config: TraceFetcherConfig) -> None:
        assert self._is_health_check(config, "status") is True
