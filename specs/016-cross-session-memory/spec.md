# Spec 016: Cross-Session Memory — User Profiles & Preferences

**Created:** 2026-04-16
**Last Updated:** 2026-04-16
**Status:** IMPLEMENTED (Phases 1–4 Complete)
**Priority:** MEDIUM — Improves personalization; non-blocking for core RAG quality
**Parent:** Christian's Architecture Review — Item E (Epistemic / Cross-Session Memory)
**Branch:** `feature/016-cross-session-memory` (merged to `main`)
**Jira:** [AI-517](https://emagineconsulting.atlassian.net/browse/AI-517) (sub-task of [AI-130](https://emagineconsulting.atlassian.net/browse/AI-130))

---

## Table of Contents

- [Problem Statement](#problem-statement)
- [Use Cases & User Stories](#use-cases--user-stories)
- [Design Principles](#design-principles)
- [Solution Architecture](#solution-architecture)
- [Data Model](#data-model)
- [Implementation Plan](#implementation-plan)
- [Configuration](#configuration)
- [Observability](#observability)
- [Risk Analysis](#risk-analysis)
- [Testing Strategy](#testing-strategy)
- [Migration & Rollout](#migration--rollout)

---

## Problem Statement

### The Session Amnesia Problem

Every Thinky conversation starts from zero. The agent has no memory of previous sessions.
This creates friction for repeat users:

1. **Repeated preference specification**: A user who always asks for financials in EUR
   must specify "in EUR" every time. The DK Sales Head who prefers bullet points gets
   prose unless they ask.

2. **Lost entity context**: If a user spent 3 turns in session A establishing that "NL"
   means "Netherlands" (not "Natural Language"), session B starts from scratch.

3. **No behavioral adaptation**: A power user who runs 10 sessions/day gets the same
   verbosity as a first-timer. The agent can't learn that this user always follows up
   SQL results with graph searches.

4. **Redundant clarifications**: The agent asks "Which department are you interested in?"
   to someone who has only ever asked about Denmark operations.

### What Existed Before This Spec (Pre-Implementation)

| Component | Status (Before) | Status (After) | Details |
|---|---|---|---|
| `graph/store.py` | Existed, unused | **Active** | Extended with `resolve_store_backend()`, `cleanup_store()`, `adelete()` on fallback |
| `graph/context.py` | `AppContext` with `user_id`, `department`, `role` | Unchanged | Per-request context from AG-UI |
| `compile_retrieval_graph()` | Did NOT pass `store` | **Passes `store`** | `graph.compile(store=store)` now called |
| Checkpointer | Active (memory/postgres) | Unchanged | Per-thread message history |
| Store | Not wired | **Wired and active** | Initialized at startup, passed to graph, used in nodes |
| User identity | Available | Unchanged | `user_id` flows from GlassBox → AG-UI → `AppContext` |
| `graph/cross_session_memory.py` | Did not exist | **Created** | 376-line module with all memory helpers |

### Key Distinction: Checkpointer vs Store

| Feature | Checkpointer | Store |
|---|---|---|
| Scope | Per-thread (conversation) | Per-user (cross-conversation) |
| Contains | Message history, state snapshots | User preferences, learned facts |
| Lifecycle | Created per conversation | Persists across conversations |
| Access | Via `thread_id` in config | Via namespace tuples in nodes |
| Already in use | Yes | No (module exists but not wired) |

### Why Not External Memory Systems?

Christian mentioned Mem0 and Zep as potential memory layers. Here's why we use LangGraph's
native Store instead:

| Criterion | LangGraph Store | Mem0/Zep |
|---|---|---|
| Dependency | Already installed (langgraph) | New dependency |
| Integration | Native `Runtime` injection into nodes | Custom integration layer |
| Persistence | Same Postgres as checkpointer | Separate database/service |
| Latency | In-process (memory) or same DB (postgres) | Network call per read/write |
| Complexity | Configuration change + node code | Service deployment + API wrapper |
| Semantic search | Supported via embeddings config | Core feature |
| Maintenance | LangChain maintains | Third-party SaaS/OSS |

**Verdict**: LangGraph's native Store provides everything we need without adding external
dependencies. It shares the same Postgres backend as the checkpointer, keeping the
infrastructure simple.

---

## Use Cases & User Stories

### US-1: Currency & Unit Preferences (HIGH value, LOW effort) — IMPLEMENTED

> As a user who always asks for rates in EUR, I want the agent to remember my preferred
> currency so I don't have to specify it every time.

**Status:** Done
**Trigger**: User says "show rates in EUR" or "convert to DKK"
**Memory**: `preferences.currency = "EUR"`
**Injection**: Agent system prompt includes `[User prefers: EUR currency]`
**Supported currencies**: EUR, DKK, USD, GBP, SEK, NOK

### US-2: Response Format Preferences (HIGH value, LOW effort) — IMPLEMENTED

> As a manager who prefers bullet points over prose, I want the agent to remember
> my formatting preference across sessions.

**Status:** Done
**Trigger**: User says "give me bullet points", "prefer tables", "be concise"
**Memory**: `preferences.response_format = "bullet_points"`, `preferences.verbosity = "concise"`
**Injection**: Agent system prompt includes `[Response format: concise bullet points]`

### US-3: Domain Focus (MEDIUM value, MEDIUM effort) — IMPLEMENTED

> As the Head of DK Sales, I want the agent to know my department context without
> me repeating it in every conversation.

**Status:** Done
**Trigger**: Inferred from `user_context.department` and `user_context.role` via `infer_profile_updates()`
**Memory**: `profile.primary_domain`, `profile.department`, `profile.role_context`
**Injection**: Agent system prompt includes domain/role context in `<user_profile>` block

### US-4: Entity Resolution Memory (MEDIUM value, HIGH effort) — DEFERRED

> As a user who clarified that "emagine" means the consulting company in our KB,
> I want the agent to remember that disambiguation.

**Status**: DEFERRED indefinitely. Requires sophisticated NLP to distinguish entity-fact
establishment from one-time references. The agent's existing `<ambiguity_handling>` prompt
section handles most disambiguation scenarios.

### US-5: Behavioral Patterns (LOW value, HIGH effort) — DEFERRED

> As a power user, I want the agent to learn that I usually want multi-paradigm
> search and follow up with visualizations.

**Status**: DEFERRED indefinitely. Requires ML-level pattern detection. The agent's
existing planner and system prompt handle multi-paradigm search well already.

---

## Design Principles

### Principle 1: Read-Heavy, Write-Light

Memory reads happen every turn (inject into system prompt). Memory writes happen
rarely (only when explicit preference signals are detected). The system is optimized
for fast reads with lazy, non-blocking writes.

### Principle 2: Explicit Over Implicit

Preferences are extracted from EXPLICIT user statements ("show me in EUR", "use bullet
points"), not from implicit behavioral patterns. This avoids phantom preferences and
keeps the system predictable.

### Principle 3: User-Scoped, Not Thread-Scoped

All memory is keyed by `user_id`. Two conversations by the same user share the same
memory. Different users never share memory, even in the same department.

### Principle 4: Idempotent Writes

Writing the same preference twice has no effect. The Store's `aput()` is a key-value
upsert — duplicate writes are naturally idempotent.

### Principle 5: Forgettable

Users can ask to "forget" a preference or reset their profile. The agent supports
`aput(key, {})` (clear) and `adelete(key)` (remove) operations.

### Principle 6: Non-Blocking

Memory writes MUST NOT add latency to the response. They run as fire-and-forget
background tasks after the main response is streamed.

### Principle 7: Graceful Degradation

If the Store is unavailable (e.g., Postgres is down), the agent works exactly as it
does today — no preferences injected, no writes attempted, no errors visible to user.

---

## Solution Architecture

### High-Level Flow

```
┌──────────────────────────────────────────────────────────┐
│                    Per-Turn Flow                         │
│                                                         │
│  1. BEFORE agent_node:                                  │
│     read_user_memory(user_id) → preferences             │
│     Inject into system prompt as <user_profile> block    │
│                                                         │
│  2. DURING agent_node:                                  │
│     Agent uses preferences for response formatting,      │
│     currency, domain focus, etc.                         │
│                                                         │
│  3. AFTER finalize_node (fire-and-forget):              │
│     Scan final answer + user messages for preference     │
│     signals → write_user_memory(user_id, updates)        │
│                                                         │
└──────────────────────────────────────────────────────────┘
```

### Store Namespace Design

LangGraph's Store uses namespace tuples to organize data:

```
("users", "<user_id>", "preferences")     → key-value pairs
("users", "<user_id>", "profile")         → user profile metadata
("users", "<user_id>", "entities")        → resolved entity mappings (Phase 3)
```

### Component Architecture

```
┌─────────────────────────────────────────────────────────┐
│ cross_session_memory.py (NEW)                           │
│                                                         │
│  read_user_memory(store, user_id) → UserMemory          │
│    - Reads from Store namespace                          │
│    - Returns structured Pydantic model                   │
│    - Fast: single Store lookup                           │
│    - Graceful: returns empty UserMemory on failure       │
│                                                         │
│  write_user_memory(store, user_id, updates) → None      │
│    - Writes to Store namespace                           │
│    - Async fire-and-forget                               │
│    - Idempotent: upsert semantics                        │
│                                                         │
│  extract_preference_signals(messages) → dict             │
│    - Scans messages for explicit preference patterns     │
│    - Deterministic regex/keyword matching                │
│    - NO LLM call (fast, predictable)                     │
│                                                         │
│  format_memory_for_prompt(memory) → str                  │
│    - Converts UserMemory to system prompt block           │
│    - Returns empty string if no preferences set           │
│                                                         │
└─────────────────────────────────────────────────────────┘
```

### Integration Points

#### 1. Graph Compilation (`retrieval_graph.py`)

Wire the Store into the compiled graph:

```python
def compile_retrieval_graph(
    checkpointer: Any = None,
    store: Any = None,          # NEW
    use_memory: bool = True,
) -> Any:
    graph = create_retrieval_graph()
    # ...
    compile_kwargs = {}
    if cp is not None:
        compile_kwargs["checkpointer"] = cp
    if store is not None:
        compile_kwargs["store"] = store     # NEW

    return graph.compile(**compile_kwargs)
```

#### 2. App Startup (`dependencies.py` / `copilot.py`)

Initialize Store alongside checkpointer:

```python
# In dependencies.py or copilot setup
from ..graph.store import get_store, init_store

store = init_store(backend=settings.checkpointer.backend)
graph = compile_retrieval_graph(checkpointer=checkpointer, store=store)
```

#### 3. Agent Node (`agent.py`)

Read user memory and inject into system prompt:

```python
async def agent_node(state, config):
    # Read user memory from Store (if available)
    user_ctx = state.get("user_context", {})
    user_id = user_ctx.get("user_id", "")

    memory_block = ""
    if user_id:
        store = config.get("store")  # Injected by graph.compile(store=...)
        if store:
            memory = await read_user_memory(store, user_id)
            memory_block = format_memory_for_prompt(memory)

    # Inject into system prompt
    prompt_content = _build_system_prompt(
        state, tools, registry,
        planner_guidance=planner_guidance,
        user_memory=memory_block,        # NEW parameter
    )
```

The `<user_profile>` block is injected into the system prompt AFTER `<app_context>`:

```xml
<user_profile>
This user has established the following preferences in previous sessions:
- Preferred currency: EUR
- Response format: concise bullet points
- Primary domain interest: Denmark operations

Respect these preferences unless the user explicitly overrides them in this session.
</user_profile>
```

#### 4. Finalize Node (`finalize.py`) — Write Memory

After computing metadata, scan for preference signals and write:

```python
async def finalize_node(state, config):
    # ... existing finalize logic ...

    # Cross-session memory: extract and persist preference signals
    user_ctx = state.get("user_context", {})
    user_id = user_ctx.get("user_id", "")
    if user_id:
        store = config.get("store")
        if store:
            signals = extract_preference_signals(messages)
            if signals:
                await write_user_memory(store, user_id, signals)
```

**Important**: The write happens in finalize (the last node before END), not as a
background task, because LangGraph Store operations within a node are transactional
with the state update. However, the write is fast (single key-value upsert) and
doesn't block the response stream (the response was already streamed by the agent node).

### Store Access in Nodes (Implemented Pattern)

Nodes declare `*, store: Any = None` as a keyword argument. LangGraph injects the Store
when the graph is compiled with `store=...`. However, injection is not always consistent
across LangGraph runtime versions, so we implemented a robust fallback:

```python
from ..cross_session_memory import resolve_runtime_store

async def my_node(
    state: RetrievalState,
    config: RunnableConfig,
    *,
    store: Any = None,  # LangGraph may inject this
) -> dict:
    resolved_store = resolve_runtime_store(config, store)
    # resolved_store checks:
    # 1. Explicit store kwarg (preferred)
    # 2. config["configurable"]["__pregel_runtime"].store (fallback)
    # 3. Returns None if neither available
```

This `resolve_runtime_store` pattern is used in `agent_node`, `direct_response_node`,
and `finalize_node`.

---

## Data Model

### UserMemory (Pydantic Model)

```python
class UserPreferences(BaseModel):
    """User preferences persisted across sessions."""
    currency: str = ""                    # e.g., "EUR", "DKK", "USD"
    response_format: str = ""            # "bullet_points", "tables", "prose"
    language: str = ""                    # preferred response language
    verbosity: str = ""                  # "concise", "detailed", "executive"
    updated_at: str = ""                 # ISO timestamp of last update

class UserProfile(BaseModel):
    """User profile metadata."""
    primary_domain: str = ""             # e.g., "denmark_operations"
    department: str = ""                 # inferred or explicit
    role_context: str = ""               # e.g., "Head of DK Sales"
    updated_at: str = ""

class UserMemory(BaseModel):
    """Complete cross-session memory for a user."""
    preferences: UserPreferences = UserPreferences()
    profile: UserProfile = UserProfile()
```

### Store Schema

| Namespace | Key | Value | Size |
|---|---|---|---|
| `("users", user_id, "preferences")` | `"main"` | `UserPreferences.model_dump()` | ~200 bytes |
| `("users", user_id, "profile")` | `"main"` | `UserProfile.model_dump()` | ~200 bytes |

Total per-user storage: < 1 KB. For 10,000 users: < 10 MB.

### Preference Signal Patterns

Deterministic pattern matching for extracting preferences from messages:

```python
CURRENCY_PATTERNS = [
    (r"\b(?:show|display|convert|give)\s+(?:me\s+)?(?:in|to)\s+(EUR|DKK|USD|GBP|SEK|NOK)\b", "currency"),
    (r"\bprefer\s+(\w+)\s+currency\b", "currency"),
    (r"\balways\s+(?:use|show)\s+(\w+)\b", "currency"),
]

FORMAT_PATTERNS = [
    (r"\b(?:use|give me|prefer)\s+bullet\s*points?\b", "response_format", "bullet_points"),
    (r"\b(?:use|give me|prefer)\s+tables?\b", "response_format", "tables"),
    (r"\b(?:be|keep it)\s+(?:concise|brief|short)\b", "verbosity", "concise"),
    (r"\b(?:be|give me)\s+(?:detailed|thorough|comprehensive)\b", "verbosity", "detailed"),
]

FORGET_PATTERNS = [
    (r"\bforget\s+(?:my\s+)?(?:preferences?|settings?|profile)\b", "reset_all"),
    (r"\bforget\s+(?:my\s+)?(?:currency|format)\s+preference\b", "reset_field"),
    (r"\breset\s+(?:my\s+)?(?:preferences?|settings?)\b", "reset_all"),
]
```

---

## Implementation Plan

### Phase 1: Store Wiring (Foundation) — COMPLETED

**Status:** Done
**Files:** `retrieval_graph.py`, `dependencies.py`, `copilot.py`, `store.py`, `server.py`

1. `compile_retrieval_graph()` now accepts and passes `store` parameter to `graph.compile()`
2. `dependencies.py` `get_graph()` initializes Store via `get_store()` when `cross_session_memory.enabled`
3. `copilot.py` `register_copilot_endpoint()` does the same for the AG-UI path
4. `store.py` extended with `resolve_store_backend()` (SQLite→memory fallback), `cleanup_store()`, and PostgresStore context manager lifecycle management
5. `server.py` lifespan integrates `init_store()` at startup and `cleanup_store()` at shutdown
6. Store access in nodes uses `resolve_runtime_store(config, store)` — a robust fallback that checks the explicit `store` kwarg first, then falls back to `config["configurable"]["__pregel_runtime"].store`

**Validation:** Docker container logs confirm `cross_session_store_ready` with `backend=postgres` and `graph_compiled` with `has_store: true`.

### Phase 2: Memory Read Path (Core) — COMPLETED

**Status:** Done
**Files:** `cross_session_memory.py` (new, 376 lines), `agent.py`, `direct_response.py`, `core/config.py`, `configs/infra.yaml`

1. Created `src/retrieval_agent/graph/cross_session_memory.py` with Pydantic models (`UserPreferences`, `UserProfile`, `UserMemory`)
2. `read_user_memory(store, user_id)` reads from Store with graceful fallback (returns empty `UserMemory` on any failure)
3. `format_memory_for_prompt(memory)` renders `<user_profile>` XML block with configurable `max_preferences` cap and optional forget hint
4. `agent_node` reads user memory and injects via `_build_system_prompt(user_memory=memory_block)` — appended into the `{tool_guide}` suffix of `AGENT_SYSTEM_PROMPT`
5. `direct_response_node` also reads and injects memory into `DIRECT_SYSTEM_PROMPT` — ensures personalization even on the no-tools path
6. `CrossSessionMemoryConfig` added to `core/config.py` with `Field` validators (`ge=1, le=20` for max_preferences)
7. `cross_session_memory:` section added to `configs/infra.yaml`

**Validation:** Structured logs confirm `cross_session_memory_read` events with preference counts and prompt char stats.

### Phase 3: Memory Write Path (Preference Extraction) — COMPLETED

**Status:** Done
**Files:** `cross_session_memory.py`, `finalize.py`

1. `extract_preference_signals(messages)` — deterministic regex-based extraction covering:
   - Currency preferences: "show in EUR", "prefer DKK", "always use USD" (6 currency codes)
   - Format preferences: bullet points, tables, prose
   - Verbosity preferences: concise, detailed, executive
   - Language preferences: english, danish, swedish, norwegian, german
2. `write_user_memory(store, user_id, updates)` — idempotent upsert with:
   - `_reset_all` support (global preference wipe via `adelete`)
   - `_reset_fields` support (per-field reset: "forget my currency preference")
   - Change detection: only writes when values actually differ (avoids unnecessary Store writes)
   - `updated_at` timestamp on every mutation
3. `finalize_node()` calls `extract_preference_signals()` + `infer_profile_updates()` and writes to Store
4. Phoenix span attributes on finalize: `cross_session_memory.write_attempted`, `cross_session_memory.signal_count`

**Validation:** curl tests confirmed preferences written to PostgresStore and read back in subsequent conversations. Docker logs show `cross_session_memory_finalize` events.

### Phase 4: Profile Inference (Enhancement) — COMPLETED

**Status:** Done
**Files:** `cross_session_memory.py`, `finalize.py`

1. `infer_profile_updates(user_context)` extracts `department` → `primary_domain` + `department`, `role` → `role_context` from trusted request-scoped user context
2. Profile updates written alongside preference signals in `finalize_node()`
3. Whitespace-only and empty values are safely ignored

**Validation:** Unit tests confirm correct mapping; Docker tests confirm profile data persisted.

### Phase 5: Entity Resolution Memory — DEFERRED

**Status:** Deferred indefinitely
**Reason:** Requires sophisticated NLP to distinguish when a user is establishing an entity fact ("when I say emagine, I mean the consulting company") vs making a one-time reference. The existing ambiguity handling in the agent prompt (`<ambiguity_handling>` section) addresses most disambiguation scenarios. Will reconsider if users report repeated disambiguation frustration.

---

## Configuration

### `infra.yaml` (as deployed)

```yaml
graph:
  # ... existing config ...

  # Cross-Session Memory (User Preferences & Profiles)
  cross_session_memory:
    enabled: true
    # Optional backend override: "memory" or "postgres".
    # Empty string means "follow checkpointer.backend".
    store_backend: ""                    # Override via GRAPH__CROSS_SESSION_MEMORY__STORE_BACKEND
    max_preferences_in_prompt: 10     # Cap injected preference lines (validated: 1–20)
    auto_extract_preferences: true    # Persist explicit preference signals from user messages
    forget_hint_enabled: true         # Include reset hint in injected prompt block
```

**Note:** The original draft used `${CROSS_SESSION_MEMORY__STORE_BACKEND:}` placeholder syntax,
which caused a `StoreError` at startup because Pydantic resolved the unset variable as the
literal placeholder string. Fixed by setting `store_backend: ""` directly and relying on
`GRAPH__CROSS_SESSION_MEMORY__STORE_BACKEND` env var override when needed.

### Environment Variable Overrides

```bash
GRAPH__CROSS_SESSION_MEMORY__ENABLED=true
GRAPH__CROSS_SESSION_MEMORY__STORE_BACKEND=postgres
GRAPH__CROSS_SESSION_MEMORY__MAX_PREFERENCES_IN_PROMPT=10
GRAPH__CROSS_SESSION_MEMORY__AUTO_EXTRACT_PREFERENCES=true
```

---

## Observability

### Structured Logs

```python
# On read
logger.info(
    "cross_session_memory_read",
    user_id=user_id[:8],
    has_preferences=bool(memory.preferences.currency or memory.preferences.response_format),
    preference_count=sum(1 for f in memory.preferences.model_fields if getattr(memory.preferences, f)),
    profile_domain=memory.profile.primary_domain or "(none)",
)

# On write
logger.info(
    "cross_session_memory_write",
    user_id=user_id[:8],
    signals_detected=list(signals.keys()),
    signal_count=len(signals),
)

# On forget
logger.info(
    "cross_session_memory_reset",
    user_id=user_id[:8],
    reset_type="all" or "field",
    field=field_name,
)
```

### Phoenix Span Attributes

```python
add_node_attributes(
    "agent",
    **{
        "cross_session_memory.enabled": True,
        "cross_session_memory.user_has_preferences": has_prefs,
        "cross_session_memory.preference_count": pref_count,
        "cross_session_memory.prompt_chars_injected": len(memory_block),
    },
)
```

---

## Risk Analysis

### Risk 1: Stale or Wrong Preferences

**Severity:** MEDIUM | **Likelihood:** MEDIUM

A user says "show me in EUR" once for a specific query, and the system remembers it
permanently even though they usually want DKK.

**Mitigation:**
- Only extract from EXPLICIT preference statements (not one-time instructions)
- Pattern matching requires intent words: "always", "prefer", "default to"
- "Forget" command is prominently supported
- Preferences have `updated_at` — stale preferences (>90 days?) could auto-expire

### Risk 2: Store Latency Adds to Response Time

**Severity:** LOW | **Likelihood:** LOW

Reading from Store adds latency to the agent node.

**Mitigation:**
- InMemoryStore: <1ms read latency
- PostgresStore: single SELECT query, <5ms with connection pool
- Read happens once per turn (not per iteration)
- Graceful degradation: if Store read fails, agent works without preferences

### Risk 3: Preference Extraction False Positives

**Severity:** LOW | **Likelihood:** MEDIUM

Regex patterns match text that isn't a preference statement, e.g., "The report shows
rates in EUR" extracted as a currency preference.

**Mitigation:**
- Patterns require COMMAND intent words ("show me", "give me", "use", "prefer")
- NOT: passive mentions ("the report shows", "rates in EUR were higher")
- Conservative matching: rather miss a preference than create a wrong one
- User can always reset with "forget my preferences"

### Risk 4: Multi-User Conflicts in Dev Mode

**Severity:** LOW | **Likelihood:** LOW

InMemoryStore is shared across all requests in dev mode. If two developers use the
same instance, their preferences could collide.

**Mitigation:**
- Preferences are namespaced by `user_id`
- Different users get different namespaces
- Only an issue if two developers share the same `user_id` (unlikely)

### Risk 5: Privacy Concerns — Storing User Behavior

**Severity:** MEDIUM | **Likelihood:** LOW

Storing user preferences raises data privacy questions.

**Mitigation:**
- Only store EXPLICIT preferences, not behavioral patterns
- No personal data beyond what's already in `user_context`
- "Forget" command provides full data deletion
- Preferences are namespaced and only accessible to the owning user
- Same Postgres instance as conversation history (already stores user data)

### Second-Order Consequences

1. **Prompt size impact**: User preferences add ~100–300 chars to the system prompt.
   With prompt caching enabled, this is in the dynamic suffix (not cached prefix), so
   it doesn't affect cache hit rates. The delta is negligible.

2. **State distillation interaction** (Spec 015): Cross-session memory is injected into
   the system prompt, NOT into the message list. It is completely independent of state
   distillation. Both features can be enabled simultaneously without conflict.

3. **Persona templates interaction**: The existing `template_prompt` from GlassBox provides
   persona instructions (e.g., "You are a legal advisor"). Cross-session memory preferences
   COMPLEMENT personas — they don't conflict. The `<user_profile>` block is injected AFTER
   `<user_persona>` and handles orthogonal concerns (currency, format).

4. **Frontend visibility**: User preferences are NOT exposed in `PublicState` or AG-UI
   events. The frontend doesn't see them. If GlassBox later wants to display/edit
   preferences, a dedicated API endpoint would be needed (out of scope).

---

## Testing Strategy

### Unit Tests — 38 Tests (All Passing)

**File:** `tests/unit/test_cross_session_memory.py`

Coverage by function:

| Function | Tests | Key Scenarios |
|---|---|---|
| `read_user_memory` | 4 | Defaults, round-trip, `None` store, empty `user_id` |
| `write_user_memory` | 4 | Reset all, per-field reset, no-op on empty, idempotency |
| `extract_preference_signals` | 10 | Currency, format, passive mentions (no false positive), forget commands, language, verbosity, multi-format combos, empty messages, AI-only messages |
| `infer_profile_updates` | 2 | Empty context, whitespace-only values |
| `format_memory_for_prompt` | 4 | Empty, with fields + hint, no hint config, max preferences cap |
| `_item_value_to_dict` | 4 | None, plain dict, nested `value` key, `Item`-like objects |
| `resolve_runtime_store` | 3 | Prefers injected, falls back to `__pregel_runtime`, returns `None` |
| `resolve_store_backend` | 5 | Explicit memory/postgres, follows checkpointer, SQLite fallback, invalid raises |
| `finalize_node` integration | 2 | Persisting preferences via finalize |

**Full suite result:** 767 passed, 4 skipped across all unit tests.

### Integration Tests

Validated via Docker Compose with PostgresStore backend:
1. Container startup confirms store initialization
2. Curl tests confirm agent responds correctly with store wired
3. Empty `user_id` handled gracefully (guard clause skips reads/writes)

### Golden Query Suite Updates

No changes needed — confirmed. Cross-session memory is additive and doesn't affect
users without stored preferences (all golden suite test users).

---

## Migration & Rollout

### Rollout Status: DEPLOYED (Full Auto-Extract Enabled)

All phases deployed in a single rollout with conservative defaults:
- `enabled: true`
- `store_backend: ""` (follows checkpointer → postgres in production)
- `auto_extract_preferences: true`
- `max_preferences_in_prompt: 10`
- `forget_hint_enabled: true`

Docker container validated with PostgresStore backend. Logs confirm:
- `cross_session_store_ready` with `backend=postgres` at startup
- `graph_compiled` with `has_store: true`
- `cross_session_memory_read` on every agent/direct_response invocation
- `cross_session_memory_finalize` on every finalize invocation

### Next Steps (Future)

- Monitor for false positives in preference extraction via `cross_session_memory_finalize` logs
- Consider exposing a `/api/internal/preferences/{user_id}` endpoint for manual viewing/editing
- Consider auto-expiry of stale preferences (>90 days) — currently unlimited TTL

---

## Appendix: LangGraph Store API Reference

### Core Operations

```python
# Write
await store.aput(
    namespace=("users", user_id, "preferences"),
    key="main",
    value={"currency": "EUR", "response_format": "bullet_points"},
)

# Read
item = await store.aget(
    namespace=("users", user_id, "preferences"),
    key="main",
)
# item.value → {"currency": "EUR", ...}

# Search (list all in namespace)
items = await store.asearch(
    namespace=("users", user_id, "preferences"),
    limit=10,
)

# Delete
await store.adelete(
    namespace=("users", user_id, "preferences"),
    key="main",
)
```

### Available Backends

| Backend | Class | Persistence | Latency | Use Case |
|---|---|---|---|---|
| Memory | `InMemoryStore` | None (lost on restart) | <1ms | Development |
| PostgreSQL | `PostgresStore` | Full | ~5ms | Production |

### Node Access Pattern

When the graph is compiled with `store=...`, nodes can access it via:

```python
async def my_node(
    state: RetrievalState,
    config: RunnableConfig,
    *,
    store: BaseStore,  # Injected by LangGraph
) -> dict:
    items = await store.asearch(("users", user_id, "preferences"))
```

Or via config:

```python
async def my_node(state: RetrievalState, config: RunnableConfig) -> dict:
    store = config.get("store")
```

---

## Appendix: Prompt Injection Example

For a user with `currency: EUR`, `response_format: bullet_points`, and
`primary_domain: denmark_operations`, the injected block looks like:

```xml
<user_profile>
This user has expressed the following preferences in previous sessions.
Respect them unless explicitly overridden in this conversation.

- Preferred currency: EUR (for all rate/financial displays)
- Response format: concise bullet points
- Primary interest area: Denmark operations

The user can say "forget my preferences" to reset these at any time.
</user_profile>
```

This block is placed in the system prompt AFTER `</output_style>` and BEFORE
the `{app_context}` dynamic section, keeping it in the cacheable-prefix-adjacent
zone for minimal cache impact.
