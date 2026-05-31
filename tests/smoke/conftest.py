"""Conftest for smoke tests - skip unless explicitly requested.

Smoke tests make real LLM API calls and should only run when
the user passes -m smoke:

    uv run pytest -m smoke
    uv run pytest tests/smoke/ -m smoke
"""

import pytest


def pytest_collection_modifyitems(
    config: pytest.Config,
    items: list[pytest.Item],
) -> None:
    """Skip smoke tests unless -m smoke is explicitly passed."""
    marker_expr = config.getoption("-m", default="")
    if "smoke" not in str(marker_expr):
        skip_marker = pytest.mark.skip(
            reason="Smoke tests require -m smoke (real LLM calls)"
        )
        for item in items:
            if "smoke" in item.keywords:
                item.add_marker(skip_marker)
