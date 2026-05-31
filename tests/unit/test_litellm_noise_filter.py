"""Unit tests for the LiteLLM shutdown-noise log filter.

Covers: noisy records dropped on the loggers that emit them, unrelated
records pass through, fail-open on filter errors, idempotent install/uninstall,
and conditional install gated on the settings flag.
"""

from __future__ import annotations

import logging
from unittest.mock import patch

import pytest

from retrieval_agent.generation.llm import (
    _install_litellm_shutdown_filter,
    _LiteLLMShutdownFilter,
    _uninstall_litellm_shutdown_filter,
)

_SHUTDOWN_MESSAGE = (
    "Task was destroyed but it is pending! task: <Task pending name='Task-2113' "
    "coro=<LoggingWorker._worker_loop() running at "
    "/app/.venv/lib/python3.13/site-packages/litellm/litellm_core_utils/logging_worker.py:121>"
)

_PROCESS_LOG_TASK_MESSAGE = (
    "Task was destroyed but it is pending! task: <Task pending name='Task-5298' "
    "coro=<LoggingWorker._process_log_task() running at "
    "/app/.venv/lib/python3.13/site-packages/litellm/litellm_core_utils/logging_worker.py:105>"
)

_ASYNC_SUCCESS_HANDLER_MESSAGE = "coroutine 'Logging.async_success_handler' was never awaited"

_TASK_DONE_MESSAGE = "LoggingWorker error: task_done() called too many times"


def _record(logger_name: str, msg: str, level: int = logging.ERROR) -> logging.LogRecord:
    """Build a synthetic LogRecord without routing it through the logging tree."""
    return logging.LogRecord(
        name=logger_name,
        level=level,
        pathname=__file__,
        lineno=1,
        msg=msg,
        args=None,
        exc_info=None,
    )


@pytest.fixture(autouse=True)
def _clean_filters() -> None:
    """Make sure no stale filter bleeds across tests."""
    _uninstall_litellm_shutdown_filter()
    yield
    _uninstall_litellm_shutdown_filter()


class TestLiteLLMShutdownFilter:
    """Direct unit tests on the filter object."""

    def test_drops_logging_worker_record_on_litellm_logger(self) -> None:
        flt = _LiteLLMShutdownFilter()
        rec = _record("litellm", _SHUTDOWN_MESSAGE)
        assert flt.filter(rec) is False

    def test_drops_same_record_on_asyncio_logger(self) -> None:
        """asyncio is the real origin of the shutdown record."""
        flt = _LiteLLMShutdownFilter()
        rec = _record("asyncio", _SHUTDOWN_MESSAGE)
        assert flt.filter(rec) is False

    def test_passes_unrelated_asyncio_error(self) -> None:
        """Real asyncio errors from our own code must still be logged."""
        flt = _LiteLLMShutdownFilter()
        rec = _record(
            "asyncio",
            "Task exception was never retrieved: future: <Task ...>",
        )
        assert flt.filter(rec) is True

    def test_passes_real_litellm_error(self) -> None:
        """Real LiteLLM errors (e.g. bad model name) must still be logged."""
        flt = _LiteLLMShutdownFilter()
        rec = _record(
            "litellm",
            "completion() received unexpected keyword argument 'does_not_exist'",
        )
        assert flt.filter(rec) is True

    def test_filter_never_raises_on_bad_record(self) -> None:
        """Fail-open: exceptions in getMessage() return True, not raise."""

        class _BadRecord:
            def getMessage(self) -> str:  # noqa: N802 - logging API
                raise RuntimeError("intentional")

        flt = _LiteLLMShutdownFilter()
        assert flt.filter(_BadRecord()) is True


class TestInstallGating:
    """Tests for installation/flag gating semantics."""

    def test_install_attaches_to_litellm_and_asyncio_loggers(self) -> None:
        _install_litellm_shutdown_filter()
        # ``py.warnings`` covers RuntimeWarnings routed via
        # logging.captureWarnings (the ``coroutine 'Logging
        # .async_success_handler' was never awaited`` line K8s caught).
        for name in ("LiteLLM", "litellm", "asyncio", "py.warnings"):
            lg = logging.getLogger(name)
            assert any(isinstance(f, _LiteLLMShutdownFilter) for f in lg.filters), (
                f"expected shutdown filter on {name!r}"
            )

    def test_install_is_idempotent(self) -> None:
        _install_litellm_shutdown_filter()
        _install_litellm_shutdown_filter()
        for name in ("LiteLLM", "litellm", "asyncio", "py.warnings"):
            lg = logging.getLogger(name)
            count = sum(1 for f in lg.filters if isinstance(f, _LiteLLMShutdownFilter))
            assert count == 1, f"{name!r} has {count} shutdown filters; expected 1"

    def test_install_registers_runtime_warning_filter(self) -> None:
        """The ``coroutine 'Logging.async_success_handler' was never
        awaited`` RuntimeWarning is emitted at coroutine GC time and
        bypasses the logging filter when the warnings → logging bridge
        formats the text first. ``warnings.filterwarnings`` suppresses
        it at the source.
        """
        import warnings

        # ``catch_warnings`` snapshots+restores the warnings filter
        # state so this assertion doesn't leak into other tests. We DO
        # NOT call ``simplefilter`` inside — that would reset the
        # filter list and remove the ignore rule we just installed.
        with warnings.catch_warnings(record=True) as captured:
            warnings.resetwarnings()
            _install_litellm_shutdown_filter()
            warnings.warn(
                "coroutine 'Logging.async_success_handler' was never awaited",
                RuntimeWarning,
                stacklevel=2,
            )
            warnings.warn(
                "coroutine 'unrelated_coroutine' was never awaited",
                RuntimeWarning,
                stacklevel=2,
            )
        # The async_success_handler one must be filtered…
        assert not any("async_success_handler" in str(w.message) for w in captured), (
            "the LiteLLM RuntimeWarning should be filtered at the source"
        )
        # …but unrelated RuntimeWarnings still surface (no over-suppression).
        assert any("unrelated_coroutine" in str(w.message) for w in captured), (
            "unrelated RuntimeWarnings must NOT be suppressed"
        )

    def test_flag_off_does_not_install_filter(self) -> None:
        """Obligation #5: with flag=false, the filter is not registered.

        Drives the real ``LLMGenerator._ensure_initialized`` path with a mocked
        ``get_settings()`` so we can verify the gate without booting litellm.
        """
        from unittest.mock import MagicMock

        from retrieval_agent.generation import llm as llm_mod

        settings = MagicMock()
        settings.logging.suppress_litellm_shutdown_noise = False
        settings.model = "vertex_ai/gemini-2.5-flash"
        settings.google.project = ""
        settings.google.location = ""

        with (
            patch.object(llm_mod, "get_settings", return_value=settings),
            patch.object(llm_mod, "litellm"),
        ):
            gen = llm_mod.LLMGenerator()
            gen._settings = MagicMock(
                model="vertex_ai/gemini-2.5-flash",
                google=MagicMock(project="", location=""),
            )
            gen._ensure_initialized()

        for name in ("LiteLLM", "litellm", "asyncio"):
            lg = logging.getLogger(name)
            assert not any(isinstance(f, _LiteLLMShutdownFilter) for f in lg.filters), (
                f"shutdown filter leaked onto {name!r} with flag=False"
            )

    def test_flag_on_installs_filter(self) -> None:
        """Companion to the gate-off test: flag=true installs the filter."""
        from unittest.mock import MagicMock

        from retrieval_agent.generation import llm as llm_mod

        settings = MagicMock()
        settings.logging.suppress_litellm_shutdown_noise = True

        with (
            patch.object(llm_mod, "get_settings", return_value=settings),
            patch.object(llm_mod, "litellm"),
        ):
            gen = llm_mod.LLMGenerator()
            gen._settings = MagicMock(
                model="vertex_ai/gemini-2.5-flash",
                google=MagicMock(project="", location=""),
            )
            gen._ensure_initialized()

        asyncio_log = logging.getLogger("asyncio")
        assert any(isinstance(f, _LiteLLMShutdownFilter) for f in asyncio_log.filters)


class TestExpandedShutdownNoiseSubstrings:
    """New substrings added to catch shutdown records the original fix missed."""

    def test_drops_process_log_task_record(self) -> None:
        from retrieval_agent.generation.llm import _LiteLLMShutdownFilter as _F

        flt = _F()
        msg = (
            "Task was destroyed but it is pending! task: <Task pending "
            "name='Task-5298' coro=<LoggingWorker._process_log_task() running at "
            "/app/.venv/lib/python3.13/site-packages/litellm/litellm_core_utils/"
            "logging_worker.py:105>"
        )
        assert flt.filter(_record("asyncio", msg)) is False

    def test_drops_async_success_handler_record(self) -> None:
        """``coroutine '...async_success_handler' was never awaited`` on shutdown."""
        from retrieval_agent.generation.llm import _LiteLLMShutdownFilter as _F

        flt = _F()
        msg = "coroutine 'Logging.async_success_handler' was never awaited"
        assert flt.filter(_record("asyncio", msg)) is False

    def test_drops_task_done_double_call_record(self) -> None:
        """Queue race at shutdown emits ``task_done() called too many times``."""
        from retrieval_agent.generation.llm import _LiteLLMShutdownFilter as _F

        flt = _F()
        msg = "LoggingWorker error: task_done() called too many times"
        assert flt.filter(_record("litellm", msg)) is False


class TestLiteLLMUnraisableHook:
    """``sys.unraisablehook`` shim for ``Exception ignored in: <coroutine ...>`` lines.

    These stderr writes bypass Python's ``logging`` module entirely, so the
    logging filter cannot catch them — only the unraisablehook can.
    """

    @pytest.fixture(autouse=True)
    def _clean_hook(self):  # noqa: ANN202
        from retrieval_agent.generation.llm import (
            _uninstall_litellm_unraisablehook,
        )

        _uninstall_litellm_unraisablehook()
        yield
        _uninstall_litellm_unraisablehook()

    def test_drops_unraisable_matching_loggingworker_object_repr(self) -> None:
        """Match when the GC'd coroutine repr contains a LoggingWorker signature."""
        from types import SimpleNamespace

        from retrieval_agent.generation.llm import _litellm_unraisablehook

        delegated: list[object] = []

        def _sentinel(_u: object) -> None:
            delegated.append(_u)

        import retrieval_agent.generation.llm as llm_mod

        llm_mod._PREVIOUS_UNRAISABLEHOOK = _sentinel

        class _FakeCoro:
            def __repr__(self) -> str:
                return "<coroutine object LoggingWorker._worker_loop at 0x7f00>"

        unraisable = SimpleNamespace(
            exc_type=RuntimeError,
            exc_value=RuntimeError("Event loop is closed"),
            exc_traceback=None,
            err_msg=None,
            object=_FakeCoro(),
        )
        _litellm_unraisablehook(unraisable)

        llm_mod._PREVIOUS_UNRAISABLEHOOK = None
        assert delegated == [], "LiteLLM-origin unraisable should be silenced"

    def test_drops_unraisable_matching_litellm_traceback(self) -> None:
        """Match when the traceback points at litellm's logging_worker module."""
        from types import SimpleNamespace

        from retrieval_agent.generation.llm import _litellm_unraisablehook

        delegated: list[object] = []

        import retrieval_agent.generation.llm as llm_mod

        llm_mod._PREVIOUS_UNRAISABLEHOOK = lambda u: delegated.append(u)

        class _Code:
            co_filename = "/app/.venv/lib/python3.13/site-packages/litellm/litellm_core_utils/logging_worker.py"

        class _Frame:
            f_code = _Code()

        class _TB:
            tb_frame = _Frame()
            tb_next = None

        unraisable = SimpleNamespace(
            exc_type=RuntimeError,
            exc_value=RuntimeError("Event loop is closed"),
            exc_traceback=_TB(),
            err_msg=None,
            object=None,
        )
        _litellm_unraisablehook(unraisable)

        llm_mod._PREVIOUS_UNRAISABLEHOOK = None
        assert delegated == [], "LiteLLM-TB unraisable should be silenced"

    def test_delegates_unrelated_unraisable_to_previous_hook(self) -> None:
        """Unraisables from our own code must reach the previous hook intact."""
        from types import SimpleNamespace

        from retrieval_agent.generation.llm import _litellm_unraisablehook

        forwarded: list[object] = []

        import retrieval_agent.generation.llm as llm_mod

        llm_mod._PREVIOUS_UNRAISABLEHOOK = lambda u: forwarded.append(u)

        unraisable = SimpleNamespace(
            exc_type=ValueError,
            exc_value=ValueError("boom in our own __del__"),
            exc_traceback=None,
            err_msg=None,
            object="<some non-litellm object>",
        )
        _litellm_unraisablehook(unraisable)

        llm_mod._PREVIOUS_UNRAISABLEHOOK = None
        assert len(forwarded) == 1

    def test_install_is_idempotent(self) -> None:
        import sys

        from retrieval_agent.generation.llm import (
            _install_litellm_unraisablehook,
            _litellm_unraisablehook,
        )

        _install_litellm_unraisablehook()
        first = sys.unraisablehook
        _install_litellm_unraisablehook()
        second = sys.unraisablehook
        assert first is second is _litellm_unraisablehook
