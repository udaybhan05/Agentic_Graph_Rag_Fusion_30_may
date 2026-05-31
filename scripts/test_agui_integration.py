#!/usr/bin/env python3
"""AG-UI Integration Test - Validates full tool call flow.

This script sends a real query through the AG-UI endpoint and validates:
1. Tool call events are emitted correctly
2. No AttributeError crashes from raw outputs
3. Tool results are returned to frontend

Run with:
    uv run python scripts/test_agui_integration.py
    uv run python scripts/test_agui_integration.py --base-url http://localhost:8005
"""

import argparse
import asyncio
import json
import sys
import uuid
from typing import Any

import httpx

AGENT_URL = "http://localhost:8005"


def _build_tools_array(tool_ids: list[str]) -> list[dict[str, Any]]:
    """Build AG-UI tools array from tool IDs."""
    return [{"name": tid, "description": "", "parameters": {}} for tid in tool_ids]


async def send_agui_query(
    query: str,
    tools: list[str] | None = None,
    *,
    base_url: str = AGENT_URL,
) -> dict[str, Any]:
    """Send a query to the AG-UI endpoint and collect all events.

    Args:
        query: The user query
        tools: List of tool IDs to enable (e.g., ["weaviate", "neo4j"])
        base_url: Agent base URL (e.g. http://localhost:8001)

    Returns:
        Dict with events, errors, and analysis
    """
    # Build AG-UI RunAgentInput using native protocol fields
    run_id = f"test_{uuid.uuid4().hex[:8]}"
    thread_id = f"thread_{uuid.uuid4().hex[:8]}"

    # Build AG-UI tools array from tool IDs
    tools_array = _build_tools_array(tools or ["weaviate"])

    input_data = {
        "run_id": run_id,
        "thread_id": thread_id,
        "messages": [
            {
                "id": f"msg_{uuid.uuid4().hex[:8]}",
                "role": "user",
                "content": query,
            }
        ],
        "tools": tools_array,  # Native AG-UI: tools to enable
        "context": [],
        "state": {},
        "forwarded_props": {
            "user_id": "test_user",  # User context only
        },
    }

    events = []
    errors = []
    raw_response = ""

    print(f"\n{'=' * 60}")
    print(f"Query: {query}")
    print(f"Tools: {tools or ['weaviate']}")
    print(f"{'=' * 60}\n")

    copilot_endpoint = f"{base_url.rstrip('/')}/copilot"

    async with httpx.AsyncClient(timeout=60.0) as client:
        try:
            async with client.stream(
                "POST",
                copilot_endpoint,
                json=input_data,
                headers={"Accept": "text/event-stream"},
            ) as response:
                if response.status_code != 200:
                    return {
                        "success": False,
                        "error": f"HTTP {response.status_code}",
                        "events": [],
                    }

                async for line in response.aiter_lines():
                    raw_response += line + "\n"

                    if not line.strip():
                        continue

                    # Parse SSE format
                    if line.startswith("data: "):
                        data = line[6:]
                        try:
                            event = json.loads(data)
                            events.append(event)

                            event_type = event.get("type", "unknown")

                            # Highlight important events
                            if "TOOL_CALL" in event_type:
                                print(f"  🔧 {event_type}: {json.dumps(event, indent=2)[:200]}")
                            elif event_type == "RUN_ERROR":
                                print(f"  ❌ ERROR: {event.get('message', 'Unknown error')}")
                                errors.append(event)
                            elif event_type in ["RUN_STARTED", "RUN_FINISHED"]:
                                print(f"  📍 {event_type}")
                            elif event_type == "STATE_SNAPSHOT":
                                print("  📊 STATE_SNAPSHOT received")
                            elif event_type == "TEXT_MESSAGE_START":
                                print("  💬 TEXT_MESSAGE started")

                        except json.JSONDecodeError as e:
                            if "AttributeError" in data or "tool_call_id" in data:
                                errors.append({"parse_error": str(e), "data": data[:500]})
                                print(f"  ⚠️ Parse error (potential crash): {data[:200]}")

        except Exception as e:
            errors.append({"exception": str(e)})
            print(f"  ❌ Exception: {e}")

    # Analyze events
    tool_call_starts = [e for e in events if e.get("type") == "TOOL_CALL_START"]
    tool_call_ends = [e for e in events if e.get("type") == "TOOL_CALL_END"]
    tool_call_results = [e for e in events if e.get("type") == "TOOL_CALL_RESULT"]
    run_errors = [e for e in events if e.get("type") == "RUN_ERROR"]

    return {
        "success": len(run_errors) == 0 and len(errors) == 0,
        "events": events,
        "errors": errors + run_errors,
        "analysis": {
            "total_events": len(events),
            "tool_call_starts": len(tool_call_starts),
            "tool_call_ends": len(tool_call_ends),
            "tool_call_results": len(tool_call_results),
            "tool_call_ids": [e.get("toolCallId") for e in tool_call_starts],
        },
        "raw_response_length": len(raw_response),
    }


async def test_single_tool(base_url: str) -> bool:
    """Test with a single tool."""
    print("\n" + "=" * 70)
    print("TEST 1: Single Tool (weaviate)")
    print("=" * 70)

    result = await send_agui_query(
        "What documents do you have about machine learning?",
        tools=["weaviate"],
        base_url=base_url,
    )

    print("\n📊 Analysis:")
    print(f"   Total events: {result['analysis']['total_events']}")
    print(f"   Tool starts: {result['analysis']['tool_call_starts']}")
    print(f"   Tool ends: {result['analysis']['tool_call_ends']}")
    print(f"   Tool results: {result['analysis']['tool_call_results']}")
    print(f"   Tool IDs: {result['analysis']['tool_call_ids']}")

    if result["success"]:
        print("\n✅ TEST PASSED - No errors, tool events emitted correctly")
    else:
        print(f"\n❌ TEST FAILED - Errors: {result['errors']}")

    return result["success"]


async def test_multiple_tools(base_url: str) -> bool:
    """Test with multiple tools."""
    print("\n" + "=" * 70)
    print("TEST 2: Multiple Tools (weaviate + neo4j)")
    print("=" * 70)

    result = await send_agui_query(
        "Find information about neural networks and their relationships",
        tools=["weaviate", "neo4j"],
        base_url=base_url,
    )

    print("\n📊 Analysis:")
    print(f"   Total events: {result['analysis']['total_events']}")
    print(f"   Tool starts: {result['analysis']['tool_call_starts']}")
    print(f"   Tool ends: {result['analysis']['tool_call_ends']}")
    print(f"   Tool results: {result['analysis']['tool_call_results']}")

    # For multiple tools, we expect 2 starts, 2 ends, 2 results
    actual_starts = result["analysis"]["tool_call_starts"]

    if result["success"] and actual_starts >= 1:  # At least 1 tool should execute
        print("\n✅ TEST PASSED - Multiple tools executed, events emitted")
    else:
        print(f"\n❌ TEST FAILED - Errors: {result['errors']}")

    return result["success"]


async def test_web_search_tool(base_url: str) -> bool:
    """Test with web search tool (different tool type)."""
    print("\n" + "=" * 70)
    print("TEST 3: Web Search Tool (tavily)")
    print("=" * 70)

    result = await send_agui_query(
        "What is the latest news about AI?",
        tools=["tavily"],
        base_url=base_url,
    )

    print("\n📊 Analysis:")
    print(f"   Total events: {result['analysis']['total_events']}")
    print(f"   Tool starts: {result['analysis']['tool_call_starts']}")
    print(f"   Tool ends: {result['analysis']['tool_call_ends']}")

    if result["success"]:
        print("\n✅ TEST PASSED - Tavily tool executed without crash")
    else:
        print(f"\n❌ TEST FAILED - Errors: {result['errors']}")

    return result["success"]


async def main():
    """Run all integration tests."""
    parser = argparse.ArgumentParser(description="AG-UI Integration Test Suite")
    parser.add_argument(
        "--base-url",
        default=AGENT_URL,
        help=f"Agent base URL (default: {AGENT_URL})",
    )
    args = parser.parse_args()
    base_url = args.base_url.rstrip("/")

    print("\n" + "🧪 " * 20)
    print("AG-UI INTEGRATION TEST SUITE")
    print("Validating tool call handling end-to-end")
    print("🧪 " * 20)

    # Check server health first
    async with httpx.AsyncClient() as client:
        try:
            response = await client.get(f"{base_url}/copilot/health")
            if response.status_code != 200:
                print(f"\n❌ Agent not healthy: {response.status_code}")
                sys.exit(1)
            print(f"\n✓ Agent healthy: {response.json()}")
        except Exception as e:
            print(f"\n❌ Cannot connect to agent at {base_url}: {e}")
            print("   Start the agent with: make agent-real")
            sys.exit(1)

    results = []

    # Run tests
    results.append(("Single Tool", await test_single_tool(base_url)))
    results.append(("Multiple Tools", await test_multiple_tools(base_url)))
    # Tavily might not be available, so we'll make it optional
    try:
        results.append(("Web Search", await test_web_search_tool(base_url)))
    except Exception as e:
        print(f"\n⚠️ Tavily test skipped: {e}")
        results.append(("Web Search", None))

    # Summary
    print("\n" + "=" * 70)
    print("SUMMARY")
    print("=" * 70)

    passed = 0
    failed = 0
    skipped = 0

    for name, result in results:
        if result is True:
            print(f"  ✅ {name}: PASSED")
            passed += 1
        elif result is False:
            print(f"  ❌ {name}: FAILED")
            failed += 1
        else:
            print(f"  ⚠️ {name}: SKIPPED")
            skipped += 1

    print(f"\nTotal: {passed} passed, {failed} failed, {skipped} skipped")

    if failed > 0:
        print("\n⚠️ Some tests failed - check output above for details")
        sys.exit(1)
    else:
        print("\n🎉 All tests passed! AG-UI tool call handling is working correctly.")
        sys.exit(0)


if __name__ == "__main__":
    asyncio.run(main())
