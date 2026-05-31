"""Phoenix observability configuration access.

Provides type-safe access to ObservabilityConfig from central settings.
All Phoenix settings are configured via:
- configs/settings.yaml (observability section)
- Environment variables (OBSERVABILITY__ENDPOINT, OBSERVABILITY__PROJECT_NAME, etc.)
"""

from functools import lru_cache

from ..core.config import ObservabilityConfig, get_observability_config

__all__ = ["get_config", "is_enabled", "ObservabilityConfig"]


@lru_cache(maxsize=1)
def get_config() -> ObservabilityConfig:
    """Get cached observability configuration.

    Returns:
        ObservabilityConfig with all Phoenix settings
    """
    return get_observability_config()


def is_enabled() -> bool:
    """Check if Phoenix observability is enabled and configured.

    Returns True when:
    - Phoenix package is installed
    - OBSERVABILITY__ENDPOINT is set (or default used)
    - observability.enabled is not False
    """
    # Import here to avoid circular dependency
    from .client import is_available

    # Must have package installed AND configured
    if not is_available():
        return False

    config = get_config()
    return config.is_configured()


def clear_cache() -> None:
    """Clear configuration cache. Useful for testing."""
    get_config.cache_clear()
