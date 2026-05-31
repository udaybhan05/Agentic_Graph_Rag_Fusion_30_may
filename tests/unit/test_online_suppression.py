"""Unit tests for online evaluation — suppress_tracing and eval_settings wiring."""

from __future__ import annotations

import inspect

from retrieval_agent.evaluation.online import run_online_evaluation


def test_run_online_evaluation_accepts_eval_settings_kwarg() -> None:
    """run_online_evaluation must accept eval_settings as a keyword argument."""
    sig = inspect.signature(run_online_evaluation)
    assert "eval_settings" in sig.parameters, (
        "run_online_evaluation must have an 'eval_settings' parameter"
    )


def test_run_online_evaluation_no_project_name_param() -> None:
    """run_online_evaluation must NOT have project_name as a positional parameter."""
    sig = inspect.signature(run_online_evaluation)
    assert "project_name" not in sig.parameters, (
        "run_online_evaluation must not have a 'project_name' parameter; "
        "project name is sourced from eval_settings.eval_project_name"
    )


def test_run_online_evaluation_eval_settings_is_optional() -> None:
    """eval_settings must be optional (default None) to preserve backward compat."""
    sig = inspect.signature(run_online_evaluation)
    param = sig.parameters["eval_settings"]
    assert param.default is None, "eval_settings parameter must default to None"
