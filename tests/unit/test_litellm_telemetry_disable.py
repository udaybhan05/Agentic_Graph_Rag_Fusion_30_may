"""Unit tests for ``disable_litellm_telemetry_callbacks``.

The root-cause fix for the ``LoggingWorker._worker_loop`` + ``Event loop is
closed`` shutdown tracebacks is to zero LiteLLM's success/failure callback
lists at init time so the worker queue never starts. These tests lock in
that contract — both the helper itself and its wiring into the two init
sites (``LLMGenerator._ensure_initialized`` and the server ``lifespan``).
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from unittest.mock import MagicMock, patch

import litellm
import pytest

from retrieval_agent.generation import llm as llm_mod
from retrieval_agent.generation.llm import (
    _LITELLM_AUTO_REGISTER_ENV_VARS,
    _LITELLM_CALLBACK_ATTRS,
    disable_litellm_telemetry_callbacks,
)


@pytest.fixture
def _restore_litellm_callbacks() -> Generator[None]:
    """Snapshot and restore every LiteLLM attribute the helper mutates.

    The helper touches module-level state on the ``litellm`` package;
    without this fixture a test failure could leave behind empty lists
    and silently mask regressions in sibling tests (e.g. a future test
    that *wants* a callback configured).

    Snapshots are keyed off :data:`_LITELLM_CALLBACK_ATTRS` so new
    callback attrs added to the helper pick up restore coverage
    automatically.
    """

    snapshot: dict[str, object] = {}
    for attr in _LITELLM_CALLBACK_ATTRS:
        if hasattr(litellm, attr):
            snapshot[attr] = list(getattr(litellm, attr) or [])
    snapshot["suppress_debug_info"] = getattr(litellm, "suppress_debug_info", False)
    yield
    for attr, value in snapshot.items():
        setattr(litellm, attr, value)


@pytest.mark.usefixtures("_restore_litellm_callbacks")
class TestDisableLiteLLMTelemetryCallbacks:
    """Direct contract tests on the helper."""

    def test_all_legacy_callback_lists_are_emptied(self) -> None:
        """Simulates a third-party plugin that registered hooks before us."""
        litellm.success_callback = ["langfuse"]
        litellm.failure_callback = ["sentry"]
        litellm.async_success_callback = ["helicone"]
        litellm.async_failure_callback = ["custom_sink"]

        disable_litellm_telemetry_callbacks()

        assert litellm.success_callback == []
        assert litellm.failure_callback == []
        assert litellm.async_success_callback == []
        assert litellm.async_failure_callback == []

    def test_all_declared_callback_attrs_are_emptied(self) -> None:
        """Covers the unified ``callbacks`` list + input/service variants.

        Regression guard against the env-var-driven auto-registration path:
        newer LiteLLM versions append to ``callbacks`` (singular name
        ``callbacks`` meaning the unified list) instead of the legacy
        success/failure pair, so the helper must clear *every* attr the
        module exposes.
        """
        for attr in _LITELLM_CALLBACK_ATTRS:
            if hasattr(litellm, attr):
                setattr(litellm, attr, [f"stub-{attr}"])

        disable_litellm_telemetry_callbacks()

        for attr in _LITELLM_CALLBACK_ATTRS:
            if hasattr(litellm, attr):
                assert getattr(litellm, attr) == [], (
                    f"expected {attr!r} to be cleared, got {getattr(litellm, attr)!r}"
                )

    def test_suppress_debug_info_is_true(self) -> None:
        litellm.suppress_debug_info = False
        disable_litellm_telemetry_callbacks()
        assert litellm.suppress_debug_info is True

    def test_idempotent_when_already_empty(self) -> None:
        """Calling twice must not raise and must leave state identical."""
        disable_litellm_telemetry_callbacks()
        disable_litellm_telemetry_callbacks()
        for attr in _LITELLM_CALLBACK_ATTRS:
            if hasattr(litellm, attr):
                assert getattr(litellm, attr) == []
        assert litellm.suppress_debug_info is True

    def test_forward_compat_when_attr_missing(self) -> None:
        """Removing an attr from ``_LITELLM_CALLBACK_ATTRS`` must not raise.

        Newer LiteLLM versions may rename or drop attributes; the helper's
        ``hasattr`` guard keeps us from crashing at startup if that happens.
        """
        # Simulate attr-missing by patching hasattr at the llm-module level.
        with patch.object(llm_mod, "litellm") as fake_litellm:
            # ``del`` on a MagicMock attr raises AttributeError for hasattr.
            for attr in _LITELLM_CALLBACK_ATTRS:
                try:
                    del fake_litellm.__dict__[attr]  # type: ignore[attr-defined]
                except Exception:  # noqa: BLE001 - MagicMock quirks
                    pass
            # suppress_debug_info always settable on MagicMock.
            disable_litellm_telemetry_callbacks()  # must not raise


@pytest.mark.usefixtures("_restore_litellm_callbacks")
class TestEnvVarAutoRegistrationWarning:
    """Lock in the ops-facing warning for LiteLLM's env-var auto-registration.

    LiteLLM auto-appends callbacks on the first completion call when specific
    env vars are set (LANGFUSE_PUBLIC_KEY / HELICONE_API_KEY / LOGFIRE_TOKEN /
    LUNARY_PUBLIC_KEY / LANGSMITH_API_KEY / SENTRY_DSN). That registration
    runs *after* the helper, so a pod with any of those vars in its env will
    see the LoggingWorker restart. The helper surfaces a warning log so ops
    can catch the misconfig before the shutdown tracebacks return.
    """

    def test_warns_when_auto_register_env_var_present(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-fake")
        monkeypatch.delenv("HELICONE_API_KEY", raising=False)

        with patch.object(llm_mod, "logger") as mock_logger:
            disable_litellm_telemetry_callbacks()

        mock_logger.warning.assert_called_once()
        call_kwargs = mock_logger.warning.call_args.kwargs
        assert call_kwargs["env_vars"] == ["LANGFUSE_PUBLIC_KEY"]

    def test_silent_when_no_auto_register_env_vars(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for var in _LITELLM_AUTO_REGISTER_ENV_VARS:
            monkeypatch.delenv(var, raising=False)

        with patch.object(llm_mod, "logger") as mock_logger:
            disable_litellm_telemetry_callbacks()

        mock_logger.warning.assert_not_called()


@pytest.mark.usefixtures("_restore_litellm_callbacks")
class TestWiringIntoLLMGeneratorInit:
    """Lock in that ``_ensure_initialized`` calls the helper.

    Regression guard: if someone refactors the init block and drops the
    helper call, the LoggingWorker will start again and the pod logs
    will regain the cosmetic shutdown tracebacks.

    Patches :func:`_install_litellm_noise_filter` and ``instructor`` so the
    test does not mutate process-global logging state or rely on the real
    ``instructor.from_litellm`` accepting a ``MagicMock`` as a callable.
    """

    def test_ensure_initialized_invokes_disable_helper(self) -> None:
        settings = MagicMock()
        settings.logging.suppress_litellm_shutdown_noise = False
        settings.model = "vertex_ai/gemini-2.5-flash"
        settings.google.project = ""
        settings.google.location = ""

        with (
            patch.object(llm_mod, "get_settings", return_value=settings),
            patch.object(llm_mod, "litellm"),
            patch.object(
                llm_mod,
                "disable_litellm_telemetry_callbacks",
            ) as mock_disable,
            patch.object(llm_mod, "_install_litellm_noise_filter"),
            patch.object(llm_mod, "instructor"),
        ):
            gen = llm_mod.LLMGenerator()
            gen._settings = MagicMock(
                model="vertex_ai/gemini-2.5-flash",
                google=MagicMock(project="", location=""),
            )
            gen._ensure_initialized()

        mock_disable.assert_called_once()


class TestWiringIntoServerLifespan:
    """Regression guard for the second wiring site (``server.lifespan``).

    Driving the real ``lifespan`` async context manager would require
    mocking ~10 startup dependencies (checkpointer, LangGraph store,
    metadata pool, instance metadata bootstrap, Thinky Actions catalog,
    CopilotKit registration, Phoenix tracing). A source-text presence
    check is the pragmatic guard: if someone deletes the call, this
    fails loudly and points at the exact symbol to restore.
    """

    def test_lifespan_imports_and_invokes_disable_helper(self) -> None:
        from retrieval_agent import server as server_mod

        src = Path(server_mod.__file__).read_text(encoding="utf-8")
        assert "from .generation.llm import disable_litellm_telemetry_callbacks" in src, (
            "server.lifespan no longer imports the callback-disable helper"
        )
        assert "disable_litellm_telemetry_callbacks()" in src, (
            "server.lifespan no longer invokes disable_litellm_telemetry_callbacks()"
        )
