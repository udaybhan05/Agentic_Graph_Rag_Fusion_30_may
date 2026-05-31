# Context Management Module

This module provides SoC-based context management for multi-turn conversations.

## Overview

The context module solves the problem of maintaining useful conversation context without overloading the LLM's context window. It provides:

- **Turn detection**: Identifies when a new user message arrives
- **State reset**: Clears iteration-specific state between turns
- **History formatting**: Creates concise summaries of previous turns
- **Result management**: Controls which tool results are included in context

## Components

| Component | File | Purpose |
|-----------|------|---------|
| `ContextConfig` | `config.py` | Configuration with separate limits for history vs results |
| `TurnTracker` | `turn_tracker.py` | Detects turn boundaries and manages turn state |
| `HistoryFormatter` | `history_formatter.py` | Formats conversation history with tool annotations |
| `ResultManager` | `result_manager.py` | Manages accumulated results with configurable retention |

## Usage

### Singletons

Singletons are in `dependencies.py` to avoid circular imports:

```python
from retrieval_agent.context import (
    get_turn_tracker,
    get_history_formatter,
    get_result_manager,
)

tracker = get_turn_tracker()
formatter = get_history_formatter()
manager = get_result_manager()
```

### Turn Tracking

```python
from retrieval_agent.context import get_turn_tracker

tracker = get_turn_tracker()

# Process a new state
result = tracker.process_state(state)

if result.is_new_turn:
    print(f"New turn detected: {result.turn_id}")
    print(f"Previous tools used: {result.turn_tools_summary}")
```

### History Formatting

```python
from retrieval_agent.context import get_history_formatter

formatter = get_history_formatter()

# Format messages with tool annotations
history_str = formatter.format_history(
    messages=messages,
    turn_tools_summary=turn_summary,
    max_turns=5
)
```

### Result Management

```python
from retrieval_agent.context import get_result_manager

manager = get_result_manager()

# Merge new results with accumulated
final_results = manager.merge_results(
    new_results=fused_results,
    accumulated=accumulated_results,
    top_k=10
)
```

## Configuration

All limits are configurable via `configs/settings.yaml`:

```yaml
generation:
  # Tool HISTORY (cheap - just tool names)
  max_tool_history_turns: 10   # Keep 10 turns of tool usage

  # Tool RESULTS (expensive - full content)
  max_tool_results_turns: 1    # Full results only for current turn

  # Message history
  generate_max_turns: 5        # Detailed Q+A for last 5 turns

  # Content truncation
  max_chars_per_result: 500    # Truncate individual results
  max_total_context_chars: 8000 # Cap total context size
```

## Turn Lifecycle

```
┌─────────────────────────────────────────────────────────────────────┐
│ Turn N arrives (new user message ID detected)                      │
├─────────────────────────────────────────────────────────────────────┤
│ 1. TurnTracker.process_state() detects new turn                    │
│ 2. Returns is_new_turn=True with previous turn summary             │
│ 3. State reset: accumulated context cleared for new turn           │
│ 4. Agent decides: call tools, respond directly, or clarify         │
│ 5. If tools: agent → tools → reflect → agent (ReAct loop)         │
│ 6. Agent produces final text response when satisfied               │
│ 7. Turn summary saved for next turn's context                      │
└─────────────────────────────────────────────────────────────────────┘
```

## Context Output Example

```
Turn 10 Context:
┌─────────────────────────────────────────────────────────────────────┐
│ [Earlier: Turns 1-4 - used weaviate(3x), neo4j(2x), tavily(1x)]    │
│                                                                     │
│ Turn 5: User: billing docs → Used: weaviate, neo4j                 │
│   Assistant: Premium and Standard plans available...               │
│                                                                     │
│ Turn 6: User: enrich with web → Used: tavily_deep                  │
│   Assistant: Web search found SAP pricing updates...               │
│                                                                     │
│ Turn 7: User: graph relationships → Used: neo4j                    │
│   Assistant: Billing connects to accounts via...                   │
│                                                                     │
│ Turn 8: User: compare pricing → Used: weaviate, tavily_deep        │
│   Assistant: Internal docs show competitive rates...               │
│                                                                     │
│ Turn 9: User: summarize → Used: weaviate                           │
│   Assistant: Key insights: 1) Premium tier...                      │
│                                                                     │
│ Turn 10 (current): [full accumulated_results available]            │
└─────────────────────────────────────────────────────────────────────┘
```

## Design Principles

1. **Separation of Concerns**: Each component handles one responsibility
2. **DRY**: Common logic extracted into reusable functions
3. **Configurable**: All limits adjustable via settings
4. **Scalable**: Easy to extend with new formatting strategies
5. **No Circular Imports**: Singletons in separate file from api dependencies
6. **Testable**: Each component can be unit tested in isolation
