# TECH-DEBT-003: Message Pagination is Post-Load (Full Checkpoint in Memory)

**Created:** 2026-03-18
**Severity:** Medium
**Component:** `src/retrieval_agent/api/routes/conversations.py` — `get_thread_messages`
**Reporter:** Code review (Tatiana / Claude revalidation)

## Problem

`get_thread_messages` (and `get_thread_state`) pulls the **full checkpoint**
from the checkpointer, materializes all messages into memory, filters out
`system_reflect`, then slices `[-limit:]`. There is no server-side cap on
total messages — a long or adversarially long conversation loads everything
into memory before returning the last 50 messages.

## Current State

```python
# conversations.py — get_thread_messages
checkpoint_tuple = await checkpointer.aget_tuple(config)
raw_messages = _get_messages_from_checkpoint(checkpoint_tuple)
messages = _filter_system_reflect(raw_messages)

# Post-load pagination
if before:
    idx = next((i for i, m in enumerate(messages) if m.id == before), len(messages))
    messages = messages[:idx]

page = messages[-limit:]
has_more = len(messages) > limit
```

- No upper bound on `len(raw_messages)`.
- `_MAX_MESSAGE_LIMIT = 100` only caps the page size, not the total load.
- Same pattern in `get_thread_state`.

## Impact

- **Memory spikes** for very long conversations (1000+ messages).
- **Latency** proportional to total messages, not page size.
- **Potential OOM** with adversarially large checkpoints.

## Root Cause

LangGraph's `MemorySaver` and `PostgresSaver` checkpointers store
**all channel values** (including the full message list) in a single
checkpoint blob. There is no `aget_tuple(limit=N)` API — the
checkpointer always returns the full state.

## Proposed Fix

### Phase 1: Hard ceiling with truncation marker

Add a server-side cap on the number of messages materialized:

```python
_MAX_TOTAL_MESSAGES = 5_000

raw_messages = _get_messages_from_checkpoint(checkpoint_tuple)
truncated = len(raw_messages) > _MAX_TOTAL_MESSAGES
if truncated:
    raw_messages = raw_messages[-_MAX_TOTAL_MESSAGES:]

# ... existing filter + pagination ...

return ThreadMessagesResponse(
    messages=serialized,
    has_more=has_more,
    oldest_message_id=oldest_id,
    truncated=truncated,  # new field
)
```

### Phase 2: Checkpoint-level pagination (requires LangGraph changes)

If LangGraph adds a paginated checkpoint API:

```python
# Hypothetical future API
checkpoint_tuple = await checkpointer.aget_tuple(
    config,
    channel="messages",
    offset=-limit,
    limit=limit + 1,
)
```

This would be the ideal fix but depends on upstream LangGraph.

### Phase 3: Separate message store

For very high-volume deployments, store messages in a dedicated table
rather than in the checkpoint blob. This decouples message pagination
from checkpoint lifecycle.

## Acceptance Criteria

- [ ] Server-side hard ceiling on materialized messages (e.g., 5000).
- [ ] Response includes `truncated: bool` field when ceiling is hit.
- [ ] No change to pagination behavior for conversations under the ceiling.
- [ ] Documented in API response schema.
