"""Persona-handling utilities (server-side enforcement, detection helpers).

The agent's <user_persona> block (see ``graph/nodes/agent.py``) is a
prompt-engineering layer that instructs the LLM how to honour a
user-authored persona. That layer is best-effort: the model is
stochastic, and ~5%-15% of turns can drift past a strict persona
constraint (extra justification paragraph, one-word answer of the
wrong shape, etc.).

This package owns the **deterministic** complement: server-side
enforcement that runs after the model has produced its final answer
and clamps the visible reply to the persona's contract when the
persona is in "strict mode" (e.g. ``ANSWER ONLY YES OR NO``).

Intentional trust boundary: when strict-enforcement clamps the visible
answer, the model's full reasoning still lives in the Phoenix trace
span (the original answer is recorded as ``persona.strict.original_text``).
The judge always sees the unclamped text for grounding/confidence
fidelity. The clamped text is what the user sees AND what is persisted
to the conversation checkpoint, so follow-up turns are coherent
across the model's view of history and the user's view.
"""

from .strict_enforcement import (
    StrictVerdict,
    clamp_final_answer,
    classify_answer,
    is_strict_persona,
    render_strict_answer,
)

__all__ = [
    "StrictVerdict",
    "classify_answer",
    "clamp_final_answer",
    "is_strict_persona",
    "render_strict_answer",
]
