# Tasks: Perplexity Sonar Web Search Tools

**Input**: Design documents from `/specs/001-perplexity-sonar-tools/`
**Prerequisites**: plan.md, spec.md, research.md, data-model.md, contracts/

**Tests**: Included — the plan explicitly calls for unit + integration tests.

**Organization**: Tasks grouped by user story. Each story can be implemented and tested independently after the Foundational phase.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies)
- **[Story]**: Which user story this task belongs to (e.g., US1, US2, US3)
- Include exact file paths in descriptions

---

## Phase 1: Foundational (Shared Client + Configuration)

**Purpose**: Build the PerplexityClient singleton and base configuration that all 4 tools depend on. No tool can function without this phase complete.

**CRITICAL**: All user story phases are blocked until this phase is complete.

- [x] T001 Create PerplexityClient class with httpx.AsyncClient connection pooling, Bearer auth, `complete()` method, response parsing (extract answer/citations/search_results), `<think>` block stripping, and error handling (401/429/5xx/timeout return error strings) in `src/retrieval_agent/tools/definitions/web_search/_perplexity_client.py`
- [x] T002 Create `get_perplexity_client(api_key)` module-level singleton with thread-safe double-checked locking in `src/retrieval_agent/tools/definitions/web_search/_perplexity_client.py`
- [x] T003 [P] Add 4 Perplexity tool config blocks (perplexity_search, perplexity_ask, perplexity_research, perplexity_reason) under `tools.web_search` in `configs/tools.yaml` with enabled, api_key, model, timeout_seconds, max_result_chars, display_name, description, prompt_description, usage_guidance_for_llm (perplexity_search starts with "PREFERRED web search tool"), usage_guidance_for_fe, example_query, icon, status, and fallback_tools fields. Two-tier `enabled_by_default`: Tier 1 (perplexity_search, perplexity_ask) set `enabled_by_default: true`; Tier 2 (perplexity_research, perplexity_reason) set `enabled_by_default: false` — visible but user must opt in. Set Tavily `web_search.enabled_by_default: false`.
- [x] T004 [P] Add `PERPLEXITY_API_KEY: "${PERPLEXITY_API_KEY:-}"` to retrieval-agent service environment in `docker-compose.yml`
- [x] T005F Add `enabled_by_default=getattr(cfg, "enabled_by_default", False)` to `_build_web_tool_metadata()` constructor call in `src/retrieval_agent/tools/registry/loader.py` (currently missing — without it, the YAML `enabled_by_default` field is ignored for all web search tools)

**Checkpoint**: Client singleton and config ready — tool factory implementation can begin.

---

## Phase 2: User Story 1 — Quick Web Search via Perplexity (Priority: P1) + User Story 6 — Graceful Degradation (Priority: P1) MVP

**Goal**: Deliver the core quick search tool (sonar model) end-to-end. This also inherently validates US6 — the factory returns None when PERPLEXITY_API_KEY is absent, disabling the tool silently.

**Independent Test**: Send a factual query with perplexity_search in the tools list. Verify answer with citations returns within 10s. Then unset the API key, restart, and verify the tool is absent from the registry with no errors logged.

### Implementation

- [x] T005 [US1] Create `create_perplexity_search_tool(api_key)` factory returning `StructuredTool.from_function()` with Pydantic `PerplexitySearchInput(query: str)` schema, model `sonar`, timeout 10s, output format `{answer}\n\nSources:\n[1] {url}\n...` in `src/retrieval_agent/tools/definitions/web_search/perplexity_search.py`
- [x] T006 [US1] Add `create_perplexity_search_tool` export to `src/retrieval_agent/tools/definitions/web_search/__init__.py`
- [x] T007 [US1] Add `perplexity_search` registration via `_load_single_web_tool()` in `_load_web_search_tools()` in `src/retrieval_agent/tools/registry/loader.py` — import factory, add call after existing web search registrations

### Tests

- [x] T008 [P] [US1] Unit test for perplexity_search factory: returns None without API key, returns BaseTool with key, correct tool name, output formatting with mocked httpx response in `tests/unit/tools/web_search/test_perplexity_search.py`
- [x] T009 [P] [US1] Unit test for PerplexityClient: auth header sent correctly, request format matches OpenAI-compatible schema, response parsing extracts answer+citations, error handling for 401/429/5xx/timeout, `<think>` block stripping, singleton behavior in `tests/unit/tools/web_search/test_perplexity_client.py`

**Checkpoint**: Quick search works end-to-end. Without API key, tool is disabled silently (US6 verified). First Perplexity tool discoverable via `GET /api/v1/tools`.

---

## Phase 3: User Story 3 — Comprehensive Ask (Priority: P2) + User Story 2 — Deep Research (Priority: P2)

**Goal**: Add the ask tool (sonar-pro, 30s) and deep research tool (sonar-deep-research, 120s). Both are independent and can be implemented in parallel since they're separate files using the same client.

**Independent Test (Ask)**: Send an explanatory question with perplexity_ask in tools list. Verify detailed answer with citations returns within 30s.

**Independent Test (Research)**: Send a complex multi-faceted query with perplexity_research in tools list. Verify comprehensive synthesis with multiple citations returns within 120s.

### Implementation — Ask Tool (US3)

- [x] T010 [P] [US3] Create `create_perplexity_ask_tool(api_key)` factory with model `sonar-pro`, timeout 30s, max_result_chars 15000 in `src/retrieval_agent/tools/definitions/web_search/perplexity_ask.py`
- [x] T011 [US3] Add `create_perplexity_ask_tool` export to `src/retrieval_agent/tools/definitions/web_search/__init__.py` and registration via `_load_single_web_tool()` in `src/retrieval_agent/tools/registry/loader.py`

### Implementation — Deep Research Tool (US2)

- [x] T012 [P] [US2] Create `create_perplexity_research_tool(api_key)` factory with model `sonar-deep-research`, timeout 120s, max_result_chars 30000 in `src/retrieval_agent/tools/definitions/web_search/perplexity_research.py`
- [x] T013 [US2] Add `create_perplexity_research_tool` export to `src/retrieval_agent/tools/definitions/web_search/__init__.py` and registration via `_load_single_web_tool()` in `src/retrieval_agent/tools/registry/loader.py`

### Tests

- [x] T014 [P] [US3] Unit test for perplexity_ask factory: returns None without key, returns BaseTool with key, correct model and timeout in `tests/unit/tools/web_search/test_perplexity_ask.py`
- [x] T015 [P] [US2] Unit test for perplexity_research factory: returns None without key, returns BaseTool with key, correct model, 120s timeout, 30000 max_result_chars in `tests/unit/tools/web_search/test_perplexity_research.py`

**Checkpoint**: Three of four tools working. Ask fills the mid-tier gap; deep research enables complex multi-source queries. All three independently testable.

---

## Phase 4: User Story 4 — Reasoning-Enhanced Search (Priority: P3)

**Goal**: Add the reasoning tool (sonar-reasoning-pro, 30s) — the final Perplexity tool completing the full four-tool suite.

**Independent Test**: Send an analytical question requiring inference to perplexity_reason. Verify response combines web evidence with logical reasoning and cites sources within 30s.

### Implementation

- [x] T016 [US4] Create `create_perplexity_reason_tool(api_key)` factory with model `sonar-reasoning-pro`, timeout 30s, max_result_chars 15000 in `src/retrieval_agent/tools/definitions/web_search/perplexity_reason.py`
- [x] T017 [US4] Add `create_perplexity_reason_tool` export to `src/retrieval_agent/tools/definitions/web_search/__init__.py` and registration via `_load_single_web_tool()` in `src/retrieval_agent/tools/registry/loader.py`

### Tests

- [x] T018 [P] [US4] Unit test for perplexity_reason factory: returns None without key, returns BaseTool with key, correct model and timeout in `tests/unit/tools/web_search/test_perplexity_reason.py`

**Checkpoint**: All four Perplexity tools operational. Full tool suite discoverable via `GET /api/v1/tools`.

---

## Phase 5: User Story 5 — Administrator Configures Search Provider Preference (Priority: P2)

**Goal**: Ensure admins can switch the default web search provider between Perplexity and Tavily via configuration only. Perplexity is default out of the box; Tavily is positioned as alternative.

**Independent Test**: Change `usage_guidance_for_llm` in tools.yaml to position Tavily as "PREFERRED" and Perplexity as "Alternative". Restart agent. Verify agent selects Tavily for web search queries. Toggle individual tools off and verify they disappear from tool set.

### Implementation

- [x] T019 [US5] Verify `perplexity_search.usage_guidance_for_llm` starts with "PREFERRED web search tool" in `configs/tools.yaml` and that the wording positions Perplexity as the agent's default web search choice
- [x] T020 [US5] Update existing `web_search` (Tavily) tool in `configs/tools.yaml`: set `enabled_by_default: false` and update `prompt_description` to "Alternative web search — use when Perplexity search tools are unavailable or disabled"

**Checkpoint**: Default provider preference is configurable via tools.yaml wording. Each tool independently toggleable. No code changes needed to switch providers.

---

## Phase 6: Polish & Cross-Cutting Concerns

**Purpose**: Integration tests, lint verification, and end-to-end validation across all stories.

- [x] T021 [P] Create integration tests (gated on PERPLEXITY_API_KEY env var): each tool returns answer with citations for a simple query, tool discovery via GET /api/v1/tools, graceful degradation without key, and both-providers-missing scenario (unset both PERPLEXITY_API_KEY and TAVILY_API_KEY — verify system starts with no web search tools and no errors) in `tests/integration/test_perplexity_tools.py`
- [x] T022 Run `make lint` (ruff + mypy) and fix any violations across all new files
- [x] T023 Run `make test` and verify all new unit tests pass
- [x] T024 Run quickstart.md validation: start agent with key, test all 4 tools, start without key and verify degradation per `specs/001-perplexity-sonar-tools/quickstart.md`

---

## Dependencies & Execution Order

### Phase Dependencies

- **Foundational (Phase 1)**: No dependencies — start immediately
- **US1+US6 (Phase 2)**: Depends on Phase 1 (client + config) — BLOCKS remaining tools
- **US3+US2 (Phase 3)**: Depends on Phase 1 only (client). Can start in parallel with Phase 2 if desired, but Phase 2 proves the pattern first.
- **US4 (Phase 4)**: Depends on Phase 1 only (client). Can run in parallel with Phase 3.
- **US5 (Phase 5)**: Depends on Phase 1 (config exists). Can run in parallel with tool phases.
- **Polish (Phase 6)**: Depends on all previous phases complete.

### User Story Dependencies

```
Phase 1: Foundational ─────────────────────────────────────────┐
    │                                                            │
    ├── Phase 2: US1+US6 (P1) ── MVP ──────────────────────────┤
    │                                                            │
    ├── Phase 3: US3+US2 (P2) ── [P] ask + research ──────────┤
    │                                                            │
    ├── Phase 4: US4 (P3) ── reasoning ────────────────────────┤
    │                                                            │
    ├── Phase 5: US5 (P2) ── config preference ────────────────┤
    │                                                            │
    └───────────────────────────────────────── Phase 6: Polish ─┘
```

- **US1 + US6 are coupled**: Graceful degradation is inherent in the factory pattern — US6 is verified the moment US1's factory correctly returns None without a key.
- **US2, US3, US4 are fully independent**: Different files, same client. Can be implemented in any order or in parallel.
- **US5 is config-only**: No code changes — just YAML wording adjustments. Can be done anytime after Phase 1.

### Within Each User Story

1. Factory file created (tool logic)
2. Export added to `__init__.py`
3. Registration added to `loader.py`
4. Unit tests written

### Parallel Opportunities

```
# After Phase 1 completes, these can all run in parallel:
T005 (perplexity_search.py)  ║  T010 (perplexity_ask.py)  ║  T012 (perplexity_research.py)  ║  T016 (perplexity_reason.py)

# All unit tests can run in parallel (different files):
T008  ║  T009  ║  T014  ║  T015  ║  T018

# Config tasks are independent:
T003 (tools.yaml)  ║  T004 (docker-compose.yml)  ║  T019 (guidance wording)  ║  T020 (Tavily wording)
```

---

## Parallel Example: Phase 3 (Ask + Research)

```
# These two factory files have zero dependencies on each other:
Task T010: "Create perplexity_ask factory in perplexity_ask.py"
Task T012: "Create perplexity_research factory in perplexity_research.py"

# Their unit tests are also independent:
Task T014: "Unit test for perplexity_ask in test_perplexity_ask.py"
Task T015: "Unit test for perplexity_research in test_perplexity_research.py"
```

---

## Implementation Strategy

### MVP First (Phase 1 + Phase 2 = US1 + US6)

1. Complete Phase 1: PerplexityClient + config + docker-compose
2. Complete Phase 2: perplexity_search factory + registration + tests
3. **STOP and VALIDATE**: Quick search works with citations. Without key, tool disabled silently.
4. This covers 2 of 6 user stories and proves the entire integration pattern.

### Incremental Delivery

1. **Phase 1 + 2** → Client + Quick Search (MVP) — proves pattern, satisfies P1 stories
2. **Phase 3** → + Ask + Research — adds depth, handles complex queries
3. **Phase 4** → + Reasoning — completes all 4 tools
4. **Phase 5** → Provider preference wording — operational flexibility
5. **Phase 6** → Polish, integration tests, full validation
6. Each increment is independently deployable and backward-compatible.

### Aggressive Parallel Strategy

With capacity, after Phase 1:
- Developer A: US1 (perplexity_search + registration)
- Developer B: US3 (perplexity_ask + registration)
- Developer C: US2 (perplexity_research + registration)
- Developer D: US4 (perplexity_reason + registration)
- All 4 merge independently. Loader.py conflicts are trivial (additive lines).

---

## Notes

- All 4 tool factories follow identical structure (~60 lines each) — only model, timeout, descriptions, and max_result_chars differ
- `__init__.py` and `loader.py` are modified incrementally per tool — each change is additive (new import + new call), merge conflicts are trivial
- No changes needed to tool_node.py, agent.py, config.py, or pyproject.toml
- The `<think>` block stripping in PerplexityClient benefits sonar-deep-research and sonar-reasoning-pro (both emit reasoning blocks)
- Commit after each phase checkpoint for clean git history
