"""LangGraph node implementations — lean ReAct + conversational gate.

Nodes:
- conversational_gate_node: Cheap structured classifier that decides whether
  the turn needs the full agent (substantive) or can answer directly
  (greeting / acknowledgement).  Runs on ~200 input tokens and returns via
  ``Command`` with ``goto="agent" | "direct_response"``.
- agent_node: LLM with bound tools (decides tool calls or final text response).
- tool_node_fn: ToolNode wrapper with ContextVar injection + AG-UI events.
- reflect_node: Deterministic checkpoint between tool rounds (iteration guard,
  context summary) — no LLM call.
- direct_response_node: Plain LLM when no tools are enabled or the gate
  classified the turn as conversational.
- finalize_node: Deterministic observability metadata parser (reads the
  agent's own <agent_metadata> tag) plus a best-effort *parallel* LLM judge
  to validate confidence / grounding.
"""

from ._base import logger, reset_for_testing
from .agent import agent_node
from .conversational_gate import conversational_gate_node
from .direct_response import direct_response_node
from .finalize import finalize_node
from .reflect import reflect_node
from .slash_dispatch import slash_dispatch_node
from .tool_node import reset_tool_node, tool_node_fn

__all__ = [
    "agent_node",
    "conversational_gate_node",
    "direct_response_node",
    "finalize_node",
    "logger",
    "reflect_node",
    "reset_for_testing",
    "reset_tool_node",
    "slash_dispatch_node",
    "tool_node_fn",
]
