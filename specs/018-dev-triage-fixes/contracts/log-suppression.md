# Contract: LiteLLM Shutdown-Noise Log Suppression

**Branch**: `018-dev-triage-fixes` | **User Story**: US-3 (log noise)
**Status**: Phase 1 design contract; binding once tasks land.

This contract defines the substring filter that drops the cosmetic LiteLLM logging-worker shutdown signature, and the loggers it is attached to.

---

## Public surface

```python
# src/retrieval_agent/generation/llm.py  (modify existing)

_LITELLM_LOG_FILTER_SUBSTRINGS: tuple[str, ...] = (
    ...existing entries...,
    # Cosmetic shutdown noise from LiteLLM's internal LoggingWorker:
    # "Task was destroyed but it is pending! task: <Task pending name='Task-N'
    #  coro=<LoggingWorker._worker_loop() running at .../litellm/.../logging_worker.py:N>
    #  wait_for=<Future cancelled>>"
    "LoggingWorker._worker_loop",
)


def _install_litellm_noise_filter() -> None:
    ...existing logic...
    # Add asyncio logger to the registration set so the "Task was destroyed" line
    # gets dropped at its real origin.
    target_logger_names = (..., "asyncio")
    ...
```

## Behavioral contract

| Log record matches | Severity | Action |
|---|---|---|
| Message contains `LoggingWorker._worker_loop` | any | **Dropped** |
| Message contains `Event loop is closed` and originates from LiteLLM (path contains `litellm`) | any | **Dropped** (covered by the same substring above; the second pattern is a defense-in-depth safety check) |
| Any other log record on `litellm`, `LiteLLM`, `asyncio`, or any other logger | any | **Passed through unchanged** |

## Configuration

A single feature flag in `configs/infra.yaml`:

```yaml
logging:
  suppress_litellm_shutdown_noise: true
```

When `false`, the filter is not installed and behavior matches today's verbose output.

## Test obligations

Unit tests in a new `tests/unit/test_litellm_noise_filter.py`:

1. A `LogRecord` with message `"Task was destroyed but it is pending! task: <Task pending name='Task-2113' coro=<LoggingWorker._worker_loop() running at /app/.venv/lib/python3.13/site-packages/litellm/litellm_core_utils/logging_worker.py:121>"` is dropped.
2. A `LogRecord` from `asyncio` logger with the same message is dropped.
3. A `LogRecord` from `asyncio` logger with an unrelated message (e.g. `"Task exception was never retrieved"` from our own code) is **not** dropped.
4. A `LogRecord` from `litellm` logger with a real error (e.g. `"completion() received unexpected argument"`) is **not** dropped.
5. With `suppress_litellm_shutdown_noise=false`, the filter is not registered and the cosmetic line passes through.

## Failure-mode contract

- The filter `filter()` method must never raise. Any exception (e.g. record with non-string message) causes the record to be passed through (fail-open).
- Re-installation must be idempotent. The existing `_install_litellm_noise_filter()` already guards with `if not any(isinstance(f, _LiteLLMNoiseFilter) for f in lg.filters)` - the same guard applies to the asyncio logger.

## Backward compatibility

- Existing `_LITELLM_LOG_FILTER_SUBSTRINGS` entries are preserved verbatim.
- Existing test suite continues to pass with no changes (the cosmetic line was previously a passing nuisance, not an asserted behavior).
- No changes to log destinations, log formats, or log severities.
