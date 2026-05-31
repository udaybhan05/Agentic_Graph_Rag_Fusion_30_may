# TECH-DEBT-002: Export Does N Serial Checkpoint Reads

**Created:** 2026-03-18
**Severity:** Medium
**Component:** `src/retrieval_agent/api/routes/export.py`
**Reporter:** Code review (Tatiana / Claude revalidation)

## Problem

Both `_stream_json` and `_stream_csv` iterate over metadata rows and call
`await _load_conversation_messages(checkpointer, cid)` sequentially for each
conversation. For the max case (`_MAX_EXPORT_CONVERSATIONS = 500`), this means
500 serial checkpoint DB roundtrips inside a single HTTP request.

While the streaming approach keeps memory usage low (one conversation at a time),
wall-clock latency scales linearly with conversation count and holds a worker
for the entire duration.

## Current State

```python
# export.py — _stream_json
for row in rows:
    cid = row["conversation_id"]
    messages = await _load_conversation_messages(checkpointer, cid)  # serial
    entry = _row_to_export_entry(row, messages)
    yield prefix + json.dumps(entry, ensure_ascii=False)
```

- Max conversations: 500
- Each checkpoint read: ~10-50ms (depends on conversation length)
- Worst case: 500 × 50ms = 25s holding one worker

## Impact

- **High latency** for power users with many conversations.
- **Worker starvation** — one export holds a worker for 10-25 seconds.
- **No timeout** — request can run indefinitely if checkpoint reads are slow.

## Proposed Fix

### Phase 1: Bounded concurrency with `asyncio.Semaphore`

```python
import asyncio

_EXPORT_CONCURRENCY = 8

async def _stream_json_concurrent(
    rows: list[dict[str, Any]],
    checkpointer: Any,
) -> AsyncGenerator[str, None]:
    sem = asyncio.Semaphore(_EXPORT_CONCURRENCY)
    
    async def load_one(row):
        async with sem:
            cid = row["conversation_id"]
            messages = await _load_conversation_messages(checkpointer, cid)
            return _row_to_export_entry(row, messages)

    # Pre-fetch with look-ahead buffer
    tasks = [asyncio.create_task(load_one(row)) for row in rows]
    
    yield "[\n"
    for i, task in enumerate(tasks):
        entry = await task
        prefix = "" if i == 0 else ",\n"
        yield prefix + json.dumps(entry, ensure_ascii=False)
    yield "\n]\n"
```

### Phase 2: Wall-clock timeout

Add a hard timeout (e.g., 120 seconds) with partial results:

```python
async with asyncio.timeout(120):
    async for chunk in _stream_json_concurrent(rows, checkpointer):
        yield chunk
```

### Phase 3: Background export (future)

For very large exports, consider:
- Accept the export request, return a job ID immediately.
- Process in background, notify via WebSocket when ready.
- Serve the result from object storage (GCS/S3).

## Acceptance Criteria

- [ ] Export uses bounded concurrency (configurable, default 8).
- [ ] Wall-clock timeout prevents indefinite worker hold.
- [ ] Latency for 500-conversation export drops by ~4-6x.
- [ ] No change to the response format or streaming behavior.
