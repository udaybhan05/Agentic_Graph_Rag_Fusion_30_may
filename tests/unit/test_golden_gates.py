"""Unit tests for golden query suite acceptance gate enforcement."""

from __future__ import annotations

from dataclasses import dataclass

# ---------------------------------------------------------------------------
# Minimal SuiteResult stub (mirrors golden_query_suite.SuiteResult)
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class _SuiteResult:
    group: str
    name: str
    status: str  # "PASS" or "FAIL"
    http: int | None
    latency_ms: int
    note: str


def _make_result(
    group: str = "LRA",
    status: str = "PASS",
    latency_ms: int = 1000,
) -> _SuiteResult:
    return _SuiteResult(group=group, name="test", status=status, http=200, latency_ms=latency_ms, note="")


# ---------------------------------------------------------------------------
# Gate logic replicated for isolated unit testing
# ---------------------------------------------------------------------------


def _check_gates_with_config(
    results: list[_SuiteResult],
    golden_pass_ratio_min: float,
    lra_p95_latency_ms_max: int,
) -> tuple[bool, list[str]]:
    """Gate logic (mirrors golden_query_suite._check_acceptance_gates)."""
    failures: list[str] = []

    if results:
        executed = [r for r in results if r.status != "SKIP"]
        if executed:
            passed = sum(1 for r in executed if r.status == "PASS")
            pass_ratio = passed / len(executed)
            if pass_ratio < golden_pass_ratio_min:
                failures.append(
                    f"GATE FAILED: pass_ratio {pass_ratio:.2%} < {golden_pass_ratio_min:.2%}"
                )

        lra_latencies = [r.latency_ms for r in results if r.group == "LRA"]
        if lra_latencies:
            lra_sorted = sorted(lra_latencies)
            p95_index = int(len(lra_sorted) * 0.95)
            p95_latency = lra_sorted[min(p95_index, len(lra_sorted) - 1)]
            if p95_latency > lra_p95_latency_ms_max:
                failures.append(
                    f"GATE FAILED: lra_p95_latency {p95_latency}ms > {lra_p95_latency_ms_max}ms"
                )

    return len(failures) == 0, failures


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestAcceptanceGates:
    """Gate enforcement for golden suite results."""

    def test_all_pass_ratio_above_threshold(self) -> None:
        """All PASS results should satisfy golden_pass_ratio_min=1.0."""
        results = [_make_result(status="PASS") for _ in range(5)]
        passed, failures = _check_gates_with_config(results, golden_pass_ratio_min=1.0, lra_p95_latency_ms_max=15000)
        assert passed is True
        assert failures == []

    def test_pass_ratio_below_threshold_returns_failure(self) -> None:
        """Partial failures should trigger pass_ratio gate."""
        results = [_make_result(status="PASS")] * 3 + [_make_result(status="FAIL")] * 2
        passed, failures = _check_gates_with_config(results, golden_pass_ratio_min=1.0, lra_p95_latency_ms_max=15000)
        assert passed is False
        assert any("pass_ratio" in msg for msg in failures)

    def test_lra_p95_latency_above_threshold(self) -> None:
        """LRA cases with p95 > threshold should trigger lra_p95_latency gate."""
        results = [_make_result(group="LRA", status="PASS", latency_ms=20000) for _ in range(5)]
        passed, failures = _check_gates_with_config(results, golden_pass_ratio_min=1.0, lra_p95_latency_ms_max=15000)
        assert passed is False
        assert any("lra_p95_latency" in msg for msg in failures)

    def test_lra_p95_latency_within_threshold(self) -> None:
        """LRA cases with p95 <= threshold should not trigger gate."""
        results = [_make_result(group="LRA", status="PASS", latency_ms=5000) for _ in range(5)]
        passed, failures = _check_gates_with_config(results, golden_pass_ratio_min=1.0, lra_p95_latency_ms_max=15000)
        assert passed is True
        assert failures == []

    def test_gate_failure_message_contains_gate_name(self) -> None:
        """Gate failure messages must contain 'GATE FAILED: <name>'."""
        results = [_make_result(status="FAIL")]
        _, failures = _check_gates_with_config(results, golden_pass_ratio_min=1.0, lra_p95_latency_ms_max=15000)
        assert all("GATE FAILED:" in msg for msg in failures)

    def test_skip_results_excluded_from_pass_ratio(self) -> None:
        """SKIP results must not count toward pass ratio (e.g. unsupported SQL shapes)."""
        results = (
            [_make_result(group="SQL", status="PASS") for _ in range(10)]
            + [_make_result(group="SQL", status="SKIP") for _ in range(5)]
        )
        passed, failures = _check_gates_with_config(results, golden_pass_ratio_min=1.0, lra_p95_latency_ms_max=15000)
        assert passed is True
        assert failures == []

    def test_empty_results_no_gate_failure(self) -> None:
        """Empty results (no cases run) should not trigger gates."""
        passed, failures = _check_gates_with_config([], golden_pass_ratio_min=1.0, lra_p95_latency_ms_max=15000)
        assert passed is True
        assert failures == []

    def test_script_check_acceptance_gates_exists(self) -> None:
        """Verify the script has _check_acceptance_gates and it's callable."""
        import importlib.util
        import sys
        from pathlib import Path

        mod_name = "golden_query_suite_gates"
        if mod_name not in sys.modules:
            spec = importlib.util.spec_from_file_location(
                mod_name,
                Path(__file__).parent.parent.parent / "scripts" / "golden_query_suite.py",
            )
            _mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
            sys.modules[mod_name] = _mod
            spec.loader.exec_module(_mod)  # type: ignore[union-attr]
        mod = sys.modules[mod_name]
        assert callable(mod._check_acceptance_gates), "_check_acceptance_gates must be a callable in the script"
