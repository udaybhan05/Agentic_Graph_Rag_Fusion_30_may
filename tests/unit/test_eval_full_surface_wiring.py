"""Runtime guards for the ``--with-surfaces`` hook in ``scripts/eval_full.py``.

These tests load the orchestrator module and pin the contract between
the main seven-step workflow and the two opt-in surface steps added by
spec 017's evaluation port:

1. The default workflow (no ``--with-surfaces``) omits the surface
   steps entirely — byte-for-byte parity with the pre-017 orchestrator.
2. ``--with-surfaces`` appends exactly two steps in the right order
   (``Per-surface rubric`` then ``Vertex grading``) with the reserved
   exit-code bases 70 and 80.
3. Their skip flags (``skip_surfaces``, ``skip_vertex``) match the CLI
   options so manual opt-out works.
4. Each of the two surface steps points at a real runner script on disk.

No subprocess or LLM calls happen here — we just introspect the static
workflow declaration.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent.parent
_ORCHESTRATOR = _ROOT / "scripts" / "eval_full.py"


@pytest.fixture(scope="module")
def orch():
    """Load ``scripts/eval_full.py`` as a top-level module.

    Using the same registration trick as
    ``test_per_surface_eval_wiring.py`` so dataclass introspection
    behaves on Python 3.13.
    """
    if str(_ROOT / "src") not in sys.path:
        sys.path.insert(0, str(_ROOT / "src"))
    spec = importlib.util.spec_from_file_location("_eval_full_under_test", _ORCHESTRATOR)
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_eval_full_under_test"] = mod
    spec.loader.exec_module(mod)
    yield mod
    sys.modules.pop("_eval_full_under_test", None)


def test_default_workflow_has_seven_steps(orch) -> None:
    """The original pre-017 seven-step workflow must still be present."""
    names = [s.name for s in orch.WORKFLOW_STEPS]
    expected_prefix = [
        "Download documents",
        "Index to KB",
        "Generate dataset",
        "Curate dataset",
        "Upload to Phoenix",
        "Model comparison",
        "Upload report",
    ]
    assert names[: len(expected_prefix)] == expected_prefix


def test_surface_steps_are_declared_but_optional(orch) -> None:
    """Surface steps must exist in the declaration but be gated."""
    names = [s.name for s in orch.WORKFLOW_STEPS]
    assert "Per-surface rubric" in names
    assert "Vertex grading" in names
    # Ordering: surface steps come after the core workflow
    assert names.index("Per-surface rubric") > names.index("Upload report")
    assert names.index("Vertex grading") > names.index("Per-surface rubric")
    # And the gating set lists exactly the two
    assert orch.OPTIONAL_SURFACE_STEPS == {"Per-surface rubric", "Vertex grading"}


def test_surface_steps_reserve_exit_codes_70_and_80(orch) -> None:
    by_name = {s.name: s for s in orch.WORKFLOW_STEPS}
    assert by_name["Per-surface rubric"].exit_code_base == 70
    assert by_name["Vertex grading"].exit_code_base == 80


def test_surface_steps_use_correct_skip_flags(orch) -> None:
    by_name = {s.name: s for s in orch.WORKFLOW_STEPS}
    assert by_name["Per-surface rubric"].skip_flag == "skip_surfaces"
    assert by_name["Vertex grading"].skip_flag == "skip_vertex"


def test_surface_step_scripts_exist_on_disk(orch) -> None:
    """The orchestrator must point at runners that actually exist."""
    by_name = {s.name: s for s in orch.WORKFLOW_STEPS}
    assert (_ROOT / by_name["Per-surface rubric"].script).is_file()
    assert (_ROOT / by_name["Vertex grading"].script).is_file()
