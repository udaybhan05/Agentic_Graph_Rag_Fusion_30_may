"""Retry utility with exponential backoff for transient failures.

Provides a reusable async retry function that detects transient errors
(rate limits, timeouts, connection issues) and retries with configurable
exponential backoff and jitter.
"""

import asyncio
import random
from collections.abc import Awaitable, Callable

import structlog

logger = structlog.get_logger()

# Lowercase substrings that indicate transient/retryable errors.
# Patterns should be specific enough to avoid false positives
# (e.g., "status 500" not just "500" which matches "returned 500 items").
TRANSIENT_ERROR_PATTERNS: list[str] = [
    "rate limit",
    "status 429",
    "status_code=429",
    "429 too many",
    "quota",
    "timeout",
    "timed out",
    "connection refused",
    "connection reset",
    "connection error",
    "connect timeout",
    "network error",
    "network unreachable",
    "service unavailable",
    "status 503",
    "status 502",
    "status 500",
    "internal server error",
    "retryable",
]


def _is_transient(error: Exception) -> bool:
    """Check if an error is transient (retryable).

    Args:
        error: The exception to check.

    Returns:
        True if the error matches known transient patterns.
    """
    error_str = str(error).lower()
    return any(pattern in error_str for pattern in TRANSIENT_ERROR_PATTERNS)


class RetryExhaustedError(Exception):
    """Raised when all retry attempts have been exhausted.

    Attributes:
        errors: List of exceptions from each retry attempt.
    """

    def __init__(self, errors: list[Exception]):
        self.errors = errors
        attempts = len(errors)
        last_error = errors[-1] if errors else "unknown"
        super().__init__(f"All {attempts} retry attempts exhausted. Last error: {last_error}")


async def with_retry[T](
    fn: Callable[..., Awaitable[T]],
    *args: object,
    max_attempts: int = 3,
    initial_interval: float = 1.0,
    backoff_factor: float = 2.0,
    max_interval: float = 30.0,
    jitter: bool = True,
    **kwargs: object,
) -> T:
    """Retry an async function with exponential backoff on transient failures.

    Non-transient errors fail immediately without retry.

    Args:
        fn: Async callable to retry.
        *args: Positional arguments for fn.
        max_attempts: Maximum number of attempts (including first try).
        initial_interval: Initial backoff interval in seconds.
        backoff_factor: Multiplier for exponential backoff.
        max_interval: Maximum backoff interval in seconds.
        jitter: Whether to add randomization to backoff.
        **kwargs: Keyword arguments for fn.

    Returns:
        The result of fn(*args, **kwargs).

    Raises:
        RetryExhaustedError: If all retry attempts are exhausted.
        Exception: If a non-transient error occurs on the first attempt.
    """
    errors: list[Exception] = []
    interval = initial_interval

    for attempt in range(1, max_attempts + 1):
        try:
            return await fn(*args, **kwargs)
        except Exception as e:
            errors.append(e)

            if not _is_transient(e):
                logger.warning(
                    "non_transient_error",
                    attempt=attempt,
                    error=str(e),
                    error_type=type(e).__name__,
                )
                raise

            if attempt >= max_attempts:
                logger.error(
                    "retry_exhausted",
                    attempts=max_attempts,
                    last_error=str(e),
                )
                raise RetryExhaustedError(errors) from e

            # Calculate backoff with optional jitter
            sleep_time = min(interval, max_interval)
            if jitter:
                sleep_time = sleep_time * (0.5 + random.random())

            logger.warning(
                "retrying_after_transient_error",
                attempt=attempt,
                max_attempts=max_attempts,
                error=str(e),
                backoff_seconds=round(sleep_time, 2),
            )

            await asyncio.sleep(sleep_time)
            interval *= backoff_factor

    # Should never reach here, but satisfy type checker
    raise RetryExhaustedError(errors)  # pragma: no cover
