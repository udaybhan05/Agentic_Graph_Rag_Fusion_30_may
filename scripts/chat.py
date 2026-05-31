#!/usr/bin/env python3
"""Interactive CLI chat with the Retrieval Agent.

Usage:
    uv run python scripts/chat.py
    uv run python scripts/chat.py --url http://localhost:8005
    uv run python scripts/chat.py --agui  # Use AG-UI streaming (default)
    uv run python scripts/chat.py --sync  # Use sync /query endpoint

Commands during chat:
    /new     - Start new conversation
    /sources - Toggle source display
    /steps   - Toggle step details
    /tools   - Show available tools
    /quit    - Exit
"""

import argparse
import json
import sys
import uuid

import httpx
from rich.console import Console
from rich.markdown import Markdown

# Rich console for markdown rendering
console = Console()


# ANSI colors
class C:
    BOLD = "\033[1m"
    DIM = "\033[2m"
    CYAN = "\033[96m"
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    BLUE = "\033[94m"
    MAGENTA = "\033[95m"
    RED = "\033[91m"
    NC = "\033[0m"  # No Color


def print_header(conversation_id: str, mode: str) -> None:
    """Print chat header."""
    print(f"\n{C.BOLD}{C.CYAN}╭{'─' * 62}╮{C.NC}")
    print(f"   🤖 {C.BOLD}Retrieval Agent Chat{C.NC} ({mode})")
    print(f"   {C.DIM}Conversation: {conversation_id[:20]}...{C.NC}")
    print(f"   {C.DIM}Commands: /new /sources /steps /tools /quit{C.NC}")
    print(f"{C.BOLD}{C.CYAN}╰{'─' * 62}╯{C.NC}\n")


def print_steps(metadata: dict, show_steps: bool) -> None:
    """Print execution steps."""
    if not show_steps or not metadata:
        return

    counts = metadata.get("retrieval_counts", {})
    retrieval_ms = metadata.get("retrieval_latency_ms", 0)
    gen_ms = metadata.get("generation_latency_ms", 0)
    tokens = metadata.get("tokens_used", 0)

    print(f"\n{C.DIM}┌─ 🔍 Retrieval {'─' * 47}{C.NC}")
    print(f"{C.DIM}│  ├─ Weaviate: {counts.get('weaviate', 0)} results{C.NC}")
    print(f"{C.DIM}│  ├─ Neo4j:    {counts.get('neo4j', 0)} results{C.NC}")
    print(f"{C.DIM}│  └─ Fused:    {counts.get('fused', 0)} results ({retrieval_ms:.0f}ms){C.NC}")
    print(f"{C.DIM}└{'─' * 62}{C.NC}")

    print(f"{C.DIM}┌─ 🧠 Generation {'─' * 46}{C.NC}")
    print(f"{C.DIM}│  Tokens: {tokens} | Latency: {gen_ms:.0f}ms{C.NC}")
    print(f"{C.DIM}└{'─' * 62}{C.NC}")


def print_sources(sources: list, show_sources: bool) -> None:
    """Print sources used."""
    if not show_sources or not sources:
        return

    print(f"\n{C.DIM}📚 Sources:{C.NC}")
    for i, src in enumerate(sources[:5], 1):
        source_type = src.get("source", "?")
        score = src.get("score", 0)
        content = src.get("content", "")[:80].replace("\n", " ")
        print(f"{C.DIM}  {i}. [{source_type}] (score: {score:.2f}) {content}...{C.NC}")


def _build_tools_array(tool_ids: list[str]) -> list[dict]:
    """Build AG-UI tools array from tool IDs.

    Args:
        tool_ids: List of tool IDs (e.g., ["weaviate", "neo4j"])

    Returns:
        List of tool definitions in AG-UI format
    """
    # Minimal tool definitions - backend uses these to enable tools
    return [{"name": tid, "description": "", "parameters": {}} for tid in tool_ids]


def query_agui_streaming(
    client: httpx.Client,
    base_url: str,
    query: str,
    conversation_id: str,
    show_steps: bool,
    show_sources: bool,
    enabled_tools: list[str] | None = None,
    retry_with_new_thread: bool = True,
    timeout: float = 120.0,
) -> dict:
    """Send query via AG-UI /copilot endpoint and stream response.

    Args:
        enabled_tools: List of tool IDs to enable (e.g., ["weaviate", "neo4j"])
        retry_with_new_thread: If True, retry with a new thread ID on checkpoint errors.
        timeout: HTTP timeout in seconds for the streaming request.
    """
    url = f"{base_url}/copilot"

    # Build AG-UI tools array from tool IDs
    tools_array = _build_tools_array(enabled_tools or ["weaviate", "neo4j"])

    # Build AG-UI RunAgentInput using native protocol fields
    # Note: Each request should include only the NEW user message.
    # AG-UI uses the threadId to look up conversation history from checkpoints.
    payload = {
        "threadId": conversation_id,
        "runId": str(uuid.uuid4()),
        "messages": [
            {
                "id": str(uuid.uuid4()),
                "role": "user",
                "content": query,
            }
        ],
        "tools": tools_array,  # Native AG-UI: tools to enable
        "context": [],
        "state": {},
        "forwardedProps": {
            "user_id": "cli-user",  # User context only
        },
    }

    print(f"\n{C.DIM}Thinking...{C.NC}", end="", flush=True)

    sources = []
    answer_buffer = []
    tool_calls: dict[str, dict] = {}

    try:
        with client.stream(
            "POST",
            url,
            json=payload,
            headers={"Accept": "text/event-stream"},
            timeout=timeout,
        ) as response:
            if response.status_code != 200:
                print(f"\n{C.RED}Error: HTTP {response.status_code}{C.NC}")
                return {"error": True}

            for line in response.iter_lines():
                if not line or not line.startswith("data:"):
                    continue

                try:
                    data = json.loads(line[5:].strip())
                    event_type = data.get("type", "")

                    # Text streaming
                    if event_type == "TEXT_MESSAGE_CONTENT":
                        delta = data.get("delta", "")
                        if delta:
                            # Clear "Thinking..." on first token
                            if not answer_buffer:
                                print("\r" + " " * 20 + "\r", end="")
                                print(f"{C.GREEN}Agent:{C.NC} ", end="", flush=True)
                            print(delta, end="", flush=True)
                            answer_buffer.append(delta)

                    # Tool calls
                    elif event_type == "TOOL_CALL_START":
                        tool_id = data.get("toolCallId", "")
                        tool_name = data.get("toolCallName", "")
                        tool_calls[tool_id] = {"name": tool_name}
                        print(f"\n{C.DIM}  🔧 {tool_name}...{C.NC}", end="", flush=True)

                    elif event_type == "TOOL_CALL_END":
                        print(f" ✓{C.NC}")

                    # State snapshot with sources
                    elif event_type == "STATE_SNAPSHOT":
                        snapshot = data.get("snapshot", {})
                        fused = snapshot.get("fused_results", [])
                        if fused:
                            sources = fused

                    # Error event from server (AG-UI RUN_ERROR)
                    elif event_type == "RUN_ERROR":
                        error_msg = data.get("message", "Unknown error")
                        error_code = data.get("code", "")
                        if error_code == "HISTORY_NOT_FOUND" or "history not found" in error_msg.lower():
                            print(f"\n{C.YELLOW}⚠ Conversation history lost{C.NC}")
                            return {"error": True, "needs_new_thread": True}
                        print(f"\n{C.RED}Server error: {error_msg}{C.NC}")
                        return {"error": True}

                except json.JSONDecodeError:
                    continue

        if not answer_buffer:
            print("\r" + " " * 20 + "\r", end="")
            print(f"{C.GREEN}Agent:{C.NC} {C.DIM}(no response){C.NC}")

    except httpx.TimeoutException:
        print(f"\n{C.RED}Timeout waiting for response{C.NC}")
        return {"error": True}
    except httpx.ConnectError:
        print(f"\n{C.RED}Cannot connect to {base_url}{C.NC}")
        print(f"{C.DIM}  Suggestion: Start the agent with 'make agent-real'{C.NC}")
        return {"error": True}
    except (httpx.RemoteProtocolError, httpx.ReadError) as e:
        # Check if this is a checkpoint/history error (server returns 500)
        error_str = str(e).lower()
        if "message id not found" in error_str or retry_with_new_thread:
            print(f"\n{C.YELLOW}⚠ Connection interrupted{C.NC}")
            print(f"{C.DIM}  The server may have restarted. Try again or use /new.{C.NC}")
        else:
            print(f"\n{C.YELLOW}⚠ Connection interrupted{C.NC}")
            print(f"{C.DIM}  Try your query again.{C.NC}")
        return {"error": True, "retryable": True, "needs_new_thread": True}
    except Exception as e:
        error_msg = str(e)
        # Detect checkpoint history errors from server
        if "Message ID not found in history" in error_msg:
            print(f"\n{C.YELLOW}⚠ Conversation history lost (server restart?){C.NC}")
            print(f"{C.DIM}  Starting new conversation...{C.NC}")
            return {"error": True, "needs_new_thread": True}
        print(f"\n{C.RED}Unexpected error: {type(e).__name__}{C.NC}")
        print(f"{C.DIM}  {error_msg[:100]}{C.NC}")
        return {"error": True}

    print()  # Newline after streaming

    # Print sources if enabled
    print_sources(sources, show_sources)

    return {"sources": sources, "tool_calls": list(tool_calls.values())}


def query_sync(
    client: httpx.Client,
    base_url: str,
    query: str,
    conversation_id: str,
    show_steps: bool,
    show_sources: bool,
    timeout: float = 120.0,
) -> dict:
    """Send query and get full response (non-streaming)."""
    url = f"{base_url}/api/internal/query"
    payload = {"query": query, "conversation_id": conversation_id}

    print(f"\n{C.DIM}Thinking...{C.NC}", end="", flush=True)

    try:
        response = client.post(url, json=payload, timeout=timeout)
        print("\r" + " " * 20 + "\r", end="")  # Clear "Thinking..."

        if response.status_code != 200:
            print(f"{C.RED}Error: HTTP {response.status_code} - {response.text}{C.NC}")
            return {"error": True}

        data = response.json()

        answer = data.get("answer", "")
        print(f"{C.GREEN}Agent:{C.NC}")
        console.print(Markdown(answer))

        metadata = data.get("metadata", {})
        sources = data.get("sources", [])

        print_steps(metadata, show_steps)
        print_sources(sources, show_sources)

        return {"metadata": metadata, "sources": sources}

    except httpx.TimeoutException:
        print(f"\n{C.RED}Timeout waiting for response{C.NC}")
        return {"error": True}
    except httpx.ConnectError:
        print(f"\n{C.RED}Cannot connect to {base_url}{C.NC}")
        print(f"{C.DIM}  Suggestion: Start the agent with 'make agent-real'{C.NC}")
        return {"error": True}
    except (httpx.RemoteProtocolError, httpx.ReadError):
        print(f"\n{C.YELLOW}⚠ Connection interrupted{C.NC}")
        print(f"{C.DIM}  The server may have restarted. Try again.{C.NC}")
        return {"error": True, "retryable": True}
    except Exception as e:
        print(f"\n{C.RED}Unexpected error: {type(e).__name__}{C.NC}")
        print(f"{C.DIM}  {str(e)[:100]}{C.NC}")
        return {"error": True}


def fetch_tools(client: httpx.Client, base_url: str) -> list[dict]:
    """Fetch available tools from the API."""
    try:
        response = client.get(f"{base_url}/api/glass-box/tools", timeout=10.0)
        if response.status_code == 200:
            return response.json().get("tools", [])
    except Exception:
        pass
    return []


def main() -> None:
    """Main chat loop."""
    parser = argparse.ArgumentParser(description="Chat with Retrieval Agent")
    parser.add_argument("--url", default="http://localhost:8005", help="Agent URL")
    parser.add_argument(
        "--sync",
        action="store_true",
        help="Use sync /query endpoint instead of AG-UI streaming",
    )
    parser.add_argument(
        "--agui",
        action="store_true",
        default=True,
        help="Use AG-UI /copilot streaming (default)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="HTTP timeout in seconds (default: 120, auto-bumped to 360 when deep research tools are enabled)",
    )
    args = parser.parse_args()

    conversation_id = f"cli-{uuid.uuid4().hex[:8]}"
    show_sources = True
    show_steps = False
    use_agui = not args.sync

    mode = "AG-UI streaming" if use_agui else "sync"
    print_header(conversation_id, mode)

    client = httpx.Client(headers={"X-Correlation-ID": f"cli-chat-{uuid.uuid4().hex[:8]}"})

    # Fetch available tools
    tools = fetch_tools(client, args.url)
    # Default to weaviate and neo4j if no enabled_by_default specified
    enabled_tools = [t["id"] for t in tools if t.get("enabled_by_default", False)]
    if not enabled_tools:
        # Fallback: enable all available tools from the agent registry
        enabled_tools = [t["id"] for t in tools]

    # Auto-detect timeout: bump to 360s when slow tools are enabled
    _SLOW_TOOLS = {"perplexity_research", "web_research"}
    if args.timeout is not None:
        request_timeout = args.timeout
    elif _SLOW_TOOLS & set(enabled_tools):
        request_timeout = 360.0
    else:
        request_timeout = 120.0

    if tools:
        print(f"{C.DIM}Available tools: {', '.join(t['id'] for t in tools)}{C.NC}")
        print(f"{C.DIM}Enabled: {', '.join(enabled_tools)}{C.NC}")
        print(f"{C.DIM}Timeout: {request_timeout:.0f}s{C.NC}\n")

    try:
        while True:
            try:
                user_input = input(f"{C.BLUE}You:{C.NC} ").strip()
            except EOFError:
                break

            if not user_input:
                continue

            # Handle commands
            if user_input.lower() in ("/quit", "/exit", "/q"):
                print(f"\n{C.DIM}Goodbye! 👋{C.NC}\n")
                break
            elif user_input.lower() == "/new":
                conversation_id = f"cli-{uuid.uuid4().hex[:8]}"
                print_header(conversation_id, mode)
                continue
            elif user_input.lower() == "/sources":
                show_sources = not show_sources
                status = "ON" if show_sources else "OFF"
                print(f"{C.DIM}Sources display: {status}{C.NC}")
                continue
            elif user_input.lower() == "/steps":
                show_steps = not show_steps
                status = "ON" if show_steps else "OFF"
                print(f"{C.DIM}Step details: {status}{C.NC}")
                continue
            elif user_input.lower() == "/tools":
                tools = fetch_tools(client, args.url)
                if tools:
                    print(f"{C.DIM}Available tools:{C.NC}")
                    for t in tools:
                        status = "✓" if t["id"] in enabled_tools else " "
                        print(f"{C.DIM}  [{status}] {t['id']}: {t['description'][:50]}...{C.NC}")
                else:
                    print(f"{C.DIM}Could not fetch tools{C.NC}")
                continue
            elif user_input.startswith("/"):
                print(f"{C.DIM}Unknown command. Try: /new /sources /steps /tools /quit{C.NC}")
                continue

            # Send query
            if use_agui:
                result = query_agui_streaming(
                    client,
                    args.url,
                    user_input,
                    conversation_id,
                    show_steps,
                    show_sources,
                    enabled_tools,
                    timeout=request_timeout,
                )
                # Handle checkpoint/history errors by starting new conversation
                if result.get("needs_new_thread"):
                    conversation_id = f"cli-{uuid.uuid4().hex[:8]}"
                    print(f"{C.DIM}New conversation: {conversation_id[:20]}...{C.NC}")
                    # Retry the query with new thread
                    result = query_agui_streaming(
                        client,
                        args.url,
                        user_input,
                        conversation_id,
                        show_steps,
                        show_sources,
                        enabled_tools,
                        retry_with_new_thread=False,
                        timeout=request_timeout,
                    )
            else:
                query_sync(
                    client, args.url, user_input, conversation_id, show_steps, show_sources,
                    timeout=request_timeout,
                )

            print()  # Blank line between exchanges

    except KeyboardInterrupt:
        print(f"\n\n{C.DIM}Interrupted. Goodbye! 👋{C.NC}\n")
    finally:
        client.close()

    sys.exit(0)


if __name__ == "__main__":
    main()
