---
paths:
  - "tests/**/*.py"
---

# Testing Conventions

- Framework: pytest with `@pytest.mark.asyncio` for async tests
- Organization: class-based — `class TestComponentName:` with docstrings on class and methods
- Mocking: `unittest.mock` — use `AsyncMock`, `patch`, `MagicMock` (not pytest-mock)
- Integration tests: mark with `@pytest.mark.integration` (live in `tests/integration/`)
- Smoke tests: mark with `@pytest.mark.smoke` (live in `tests/smoke/`)
- Shared fixtures: `conftest.py` at each test directory level
- Cleanup: use `autouse=True` fixtures for teardown (e.g., cache clearing)
- Run: `make test` (unit), `make test-int` (integration), `make test-all`
- Pydantic validation: test with `pytest.raises(ValidationError)`
- Graceful degradation: `pytest.skip()` when external services unavailable in integration tests
