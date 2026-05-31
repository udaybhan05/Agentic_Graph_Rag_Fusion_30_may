"""Debug Callback Handler - Clean observability via LangChain callback system.

Provides structured debug output without polluting node code with print statements.
Attach to graph via RunnableConfig to enable; remove to disable.

Usage:
    from retrieval_agent.core.debug_callback import get_debug_callbacks

    # In graph invocation
    config = {"callbacks": get_debug_callbacks()}
    await graph.ainvoke(state, config=config)
"""

import os
from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.outputs import LLMResult

# ANSI color codes
COLORS = {
    "reset": "\033[0m",
    "bold": "\033[1m",
    "dim": "\033[2m",
    "red": "\033[31m",
    "green": "\033[32m",
    "yellow": "\033[33m",
    "blue": "\033[34m",
    "magenta": "\033[35m",
    "cyan": "\033[36m",
}


def _c(text: str, color: str) -> str:
    """Apply color to text."""
    return f"{COLORS.get(color, '')}{text}{COLORS['reset']}"


class PrettyDebugHandler(BaseCallbackHandler):
    """Pretty-prints execution events for terminal debugging.

    Handles chain (node), tool, and LLM events with colored, structured output.
    All output is optional - handler gracefully skips events it doesn't care about.
    """

    # Skip noisy internal chains
    ignore_chain = False
    ignore_llm = False
    ignore_agent = True  # We use nodes, not agents

    def __init__(self, verbose: bool = True) -> None:
        """Initialize handler.

        Args:
            verbose: If True, show full content. If False, show summaries only.
        """
        self.verbose = verbose
        self._chunk_counts: dict[UUID, int] = {}
        self._node_names_to_show = {
            "orchestrate",
            "execute_tools",
            "fuse",
            "reflect",
            "generate",
        }

    # -------------------------------------------------------------------------
    # Chain Events (LangGraph nodes are chains)
    # -------------------------------------------------------------------------

    def on_chain_start(
        self,
        serialized: dict[str, Any] | None,
        inputs: dict[str, Any] | None,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        """Called when a chain (node) starts."""
        # serialized can be None for some internal LangGraph chains
        if serialized is None:
            return

        name = serialized.get("name", "unknown")

        # Only show our named nodes, skip internal RunnableSequence etc.
        if name.lower() not in self._node_names_to_show:
            return

        icon = {
            "orchestrate": "🧠",
            "execute_tools": "⚡",
            "fuse": "🔄",
            "reflect": "🤔",
            "generate": "✍️",
        }.get(name.lower(), "▶")

        print(f"\n{icon} {_c(name.upper(), 'bold')}")

        if self.verbose and inputs:
            # Show key inputs
            if "query" in inputs:
                print(f"   {_c('Query:', 'dim')} {inputs['query']}")
            if "selected_tools" in inputs:
                tools = inputs.get("selected_tools", [])
                print(f"   {_c('Tools:', 'dim')} {', '.join(tools) if tools else '(none)'}")

    def on_chain_end(
        self,
        outputs: dict[str, Any],
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        **kwargs: Any,
    ) -> None:
        """Called when a chain (node) ends."""
        # Could log outputs here if needed
        pass

    def on_chain_error(
        self,
        error: BaseException,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        **kwargs: Any,
    ) -> None:
        """Called when a chain errors."""
        print(f"\n{_c('✗ ERROR:', 'red')} {error}")

    # -------------------------------------------------------------------------
    # Tool Events
    # -------------------------------------------------------------------------

    def on_tool_start(
        self,
        serialized: dict[str, Any] | None,
        input_str: str,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        inputs: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        """Called when a tool starts."""
        if serialized is None:
            return
        name = serialized.get("name", "unknown")
        # Clean up tool names (remove _search suffix from our naming)
        clean_name = name.replace("_search", "")
        print(
            f"   {_c('⚡', 'yellow')} {_c('Tool:', 'dim')} {_c(clean_name, 'bold')} → {input_str}"
        )

    def on_tool_end(
        self,
        output: Any,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        **kwargs: Any,
    ) -> None:
        """Called when a tool ends."""
        # Could show result summary here
        pass

    def on_tool_error(
        self,
        error: BaseException,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        **kwargs: Any,
    ) -> None:
        """Called when a tool errors."""
        print(f"   {_c('✗ Tool Error:', 'red')} {error}")

    # -------------------------------------------------------------------------
    # LLM Events
    # -------------------------------------------------------------------------

    def on_llm_start(
        self,
        serialized: dict[str, Any] | None,
        prompts: list[str],
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        """Called when LLM starts (for non-chat models)."""
        self._chunk_counts[run_id] = 0
        if self.verbose and prompts:
            self._print_prompt("LLM Prompt", prompts[0])

    def on_chat_model_start(
        self,
        serialized: dict[str, Any] | None,
        messages: list[list[Any]],
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        """Called when chat model starts."""
        self._chunk_counts[run_id] = 0
        if self.verbose and messages and messages[0]:
            # Show system and last user message
            for msg in messages[0]:
                msg_type = getattr(msg, "type", "unknown")
                content = getattr(msg, "content", str(msg))
                if msg_type == "system":
                    self._print_prompt("System Prompt", content)
                elif msg_type == "human":
                    self._print_prompt("User Message", content)

    def on_llm_new_token(
        self,
        token: str,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        chunk: Any = None,
        **kwargs: Any,
    ) -> None:
        """Called for each streaming token."""
        count = self._chunk_counts.get(run_id, 0) + 1
        self._chunk_counts[run_id] = count

        # Only show first few chunks to avoid spam
        if count <= 3:
            display = token.replace("\n", "↵")
            print(f"   {_c(f'[{count}]', 'dim')} {display}")
        elif count == 4:
            print(f"   {_c('...', 'dim')} (streaming)")

    def on_llm_end(
        self,
        response: LLMResult,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        **kwargs: Any,
    ) -> None:
        """Called when LLM completes."""
        count = self._chunk_counts.pop(run_id, 0)
        if count > 0:
            print(f"   {_c(f'✓ {count} chunks', 'green')}")

    def on_llm_error(
        self,
        error: BaseException,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        **kwargs: Any,
    ) -> None:
        """Called when LLM errors."""
        print(f"\n{_c('✗ LLM Error:', 'red')} {error}")

    # -------------------------------------------------------------------------
    # Custom Events (from dispatch_custom_event)
    # -------------------------------------------------------------------------

    def on_custom_event(
        self,
        name: str,
        data: Any,
        *,
        run_id: UUID,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        """Handle custom events dispatched from nodes."""
        if name == "orchestrate_decision":
            action = data.get("action", "unknown")
            tools = data.get("tools", [])
            understood = data.get("understood", "")
            icon = "🔧" if action == "use_tools" else "💬" if action == "respond" else "❓"
            print(
                f"\n{icon} {_c('Decision:', 'bold')} {_c(action, 'green' if action == 'use_tools' else 'yellow')}"
            )
            if tools:
                print(f"   {_c('Tools:', 'dim')} {', '.join(tools)}")
            print(f"   {_c('Understood:', 'dim')} {understood}")

        elif name == "fuse_complete":
            sources = data.get("sources", {})
            total = data.get("total", 0)
            print(f"\n🔄 {_c('FUSE', 'bold')} ({_c(f'total={total}', 'dim')})")
            for source, count in sources.items():
                print(f"   📄 {_c(source, 'cyan')}: {count} results")

        elif name == "retrieval_progress":
            source = data.get("source", "unknown")
            status = data.get("status", "unknown")
            icon = "⏳" if status == "start" else "✓" if status == "complete" else "✗"
            print(f"   {icon} {source}: {status}")

    # -------------------------------------------------------------------------
    # Helpers
    # -------------------------------------------------------------------------

    def _print_prompt(self, label: str, content: str) -> None:
        """Pretty print a prompt."""
        lines = content.split("\n")
        print(f"\n{_c('┌─', 'dim')} {_c(label, 'yellow')} {_c('─' * (50 - len(label)), 'dim')}")
        for line in lines:
            print(f"{_c('│', 'dim')} {line}")
        print(f"{_c('└', 'dim')}{_c('─' * 56, 'dim')}")


def is_debug_enabled() -> bool:
    """Check if debug logging is enabled."""
    env_level = os.environ.get("LOG_LEVEL", "").upper()
    if env_level:
        return env_level == "DEBUG"
    try:
        from retrieval_agent.core.config import get_settings

        settings = get_settings()
        return settings.logging.level.upper() == "DEBUG"
    except Exception:
        return False


def get_debug_callbacks() -> list[BaseCallbackHandler]:
    """Get debug callbacks if debug mode is enabled.

    Returns empty list if not in debug mode, making it safe to always call.

    Usage:
        config = {"callbacks": get_debug_callbacks()}
        await graph.ainvoke(state, config=config)
    """
    if is_debug_enabled():
        return [PrettyDebugHandler(verbose=True)]
    return []
