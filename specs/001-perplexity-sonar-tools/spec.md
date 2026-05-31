# Feature Specification: Perplexity Sonar Web Search Tools

**Feature Branch**: `001-perplexity-sonar-tools`  
**Created**: 2026-04-14  
**Status**: Draft  
**Input**: User description: "Add Perplexity Sonar integration to the RAG agent as four distinct web search tools (search, ask, research, reason) coexisting with the current web search provider, with Perplexity as the configurable default."

## Clarifications

### Session 2026-04-14

- Q: What are the per-tool latency expectations for acceptance testing? → A: Three tiers — quick search 10s, ask/reasoning 30s, deep research 120s.
- Q: How should Perplexity API rate limiting (429) be handled? → A: Treat as a standard tool error — return to agent, agent decides response. No automatic retry or failover.
- Q: How should Perplexity and Tavily tools coexist in the frontend tool selector? → A: Two-tier design. Tier 1 (enabled by default, agent-selected): perplexity_search and perplexity_ask. Tier 2 (visible but disabled by default, user-opted-in): perplexity_research and perplexity_reason. Tavily web_search: visible but disabled by default. Deep research is too slow/expensive for agent-autonomous use — the user must explicitly enable it.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Quick Web Search via Perplexity (Priority: P1)

An agent user asks a factual question that requires up-to-date web information (e.g., "What were the Q1 2026 earnings for Company X?"). The system routes the query through the quick search tool, which returns concise, cited web results. The agent uses these results to formulate a grounded answer with source attribution.

**Why this priority**: This is the core use case. Quick web search is the most frequently used search capability and replaces the existing default web search provider for everyday queries.

**Independent Test**: Can be fully tested by sending a factual query to the agent with the quick search tool enabled. Delivers immediate value by providing cited, current web results.

**Acceptance Scenarios**:

1. **Given** the agent has the quick search tool available and credentials are configured, **When** a user asks a factual question requiring current information, **Then** the agent invokes the quick search tool and returns an answer with cited web sources.
2. **Given** the agent has the quick search tool available, **When** the search returns results, **Then** each result includes a source URL and content snippet suitable for citation.

---

### User Story 2 - Deep Research for Complex Topics (Priority: P2)

A user asks a complex, multi-faceted research question (e.g., "Compare regulatory approaches to AI governance across the EU, US, and China"). The agent uses the deep research tool, which performs an in-depth, multi-step web investigation and returns a comprehensive synthesis with multiple sources.

**Why this priority**: Deep research differentiates Perplexity from standard web search by enabling the agent to handle complex queries that require synthesis across many sources — a capability not available with the existing search provider.

**Independent Test**: Can be tested by submitting a complex research question and verifying the response includes comprehensive, multi-source analysis with citations.

**Acceptance Scenarios**:

1. **Given** the agent has the deep research tool available, **When** a user asks a complex multi-faceted question, **Then** the agent invokes the deep research tool and returns a synthesized answer drawing from multiple sources.
2. **Given** a deep research request is in progress, **When** the research takes longer than a quick search, **Then** the system completes the research within 120 seconds and the agent communicates the richer results.

---

### User Story 3 - Comprehensive Answer via Ask Tool (Priority: P2)

A user asks a question that benefits from a thorough, well-structured answer (e.g., "Explain how mRNA vaccines work and their current applications"). The agent uses the ask tool, which provides a more detailed and structured response than quick search, with supporting citations.

**Why this priority**: The ask tool fills the gap between quick search (brief, factual) and deep research (long, exhaustive), giving the agent a mid-tier option for questions that need depth without full research overhead.

**Independent Test**: Can be tested by asking an explanatory question and verifying the response is more comprehensive than quick search results, with structured citations.

**Acceptance Scenarios**:

1. **Given** the agent has the ask tool available, **When** a user asks an explanatory or conceptual question, **Then** the agent returns a detailed, structured answer with supporting sources.

---

### User Story 4 - Reasoning-Enhanced Search (Priority: P3)

A user asks a question requiring logical reasoning combined with web data (e.g., "Based on current market trends, which sectors are most likely to benefit from the new trade policy?"). The agent uses the reasoning tool, which combines web search with chain-of-thought reasoning to produce an analytical, evidence-based response.

**Why this priority**: Reasoning-enhanced search is a specialized capability for analytical queries. While valuable, it serves a narrower set of use cases compared to the other search tools.

**Independent Test**: Can be tested by asking an analytical question requiring inference from web data, verifying the response includes both evidence and logical reasoning.

**Acceptance Scenarios**:

1. **Given** the agent has the reasoning tool available, **When** a user asks an analytical question requiring inference, **Then** the agent returns a response that combines web evidence with logical reasoning and cites its sources.

---

### User Story 5 - Administrator Configures Search Provider Preference (Priority: P2)

A system administrator wants to change which web search provider the agent uses by default and control which tools are enabled by default for end users. The system uses a two-tier model: Tier 1 tools (perplexity_search, perplexity_ask) are enabled by default and the agent selects them autonomously. Tier 2 tools (perplexity_research, perplexity_reason) are visible in the frontend but disabled by default — end users must explicitly toggle them on for their session. The administrator can change these defaults via configuration without redeployment.

**Why this priority**: Operational flexibility is essential. Administrators must be able to switch providers, adjust default tiers, and control cost exposure (deep research is expensive) without code changes.

**Independent Test**: Can be tested by changing the search provider configuration and verifying the agent uses the newly configured default. Verify that Tier 2 tools appear in the frontend but are toggled off by default.

**Acceptance Scenarios**:

1. **Given** Perplexity is configured as the default provider, **When** an administrator changes the configuration to use Tavily as default (enabled by default) and Perplexity tools as non-default, **Then** the agent uses Tavily for web search queries.
2. **Given** both providers are configured, **When** individual search tools are toggled off in configuration, **Then** only the enabled tools appear in the agent's available tool set.
3. **Given** the default two-tier configuration, **When** an end user opens the frontend, **Then** perplexity_search and perplexity_ask are toggled ON by default, while perplexity_research, perplexity_reason, and Tavily web_search are visible but toggled OFF.

---

### User Story 6 - Graceful Degradation Without Credentials (Priority: P1)

The system starts without Perplexity credentials configured (e.g., a development environment or a deployment where the API key hasn't been provisioned). The Perplexity search tools are silently disabled and the agent continues to function using the fallback search provider, with no errors or degraded behavior for unrelated features.

**Why this priority**: The system must never fail to start or break existing functionality due to a missing optional credential. This is critical for operational reliability.

**Independent Test**: Can be tested by starting the system without the Perplexity API key and verifying the agent starts normally, the Perplexity tools are absent from the tool set, and the fallback provider's tools work correctly.

**Acceptance Scenarios**:

1. **Given** the Perplexity API key is not configured, **When** the system starts, **Then** all Perplexity search tools are disabled and excluded from the agent's tool set.
2. **Given** the Perplexity API key is not configured, **When** the system starts, **Then** the fallback web search provider's tools remain available and functional.
3. **Given** the Perplexity API key is not configured, **When** the system starts, **Then** no errors are logged related to the missing Perplexity credential — only an informational message indicating the tools are disabled.

---

### Edge Cases

- What happens when the Perplexity API key is invalid or expired? The system should report an authentication error on tool invocation and the agent should communicate the failure gracefully to the user.
- What happens when the Perplexity service is temporarily unavailable (timeout or 5xx)? The tool invocation should fail with a clear error; the agent decides whether to retry or inform the user.
- What happens when a deep research request exceeds the tool's timeout? The system should return a timeout error rather than hanging indefinitely.
- What happens when both providers' credentials are missing? No web search tools are available; the agent operates without web search capability and informs the user it cannot access web sources.
- What happens when a search returns zero results? The tool returns an empty result set with appropriate messaging; the agent communicates that no relevant web sources were found.
- What happens when the Perplexity API rate-limits requests (HTTP 429)? The tool returns a rate-limit error to the agent, same as any other tool error. No automatic retry or failover. The agent decides whether to inform the user or try a different approach.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: System MUST provide four distinct web search tools: quick search, comprehensive ask, deep research, and reasoning-enhanced search.
- **FR-002**: Each of the four search tools MUST be independently enableable and disableable via configuration, with a configurable `enabled_by_default` flag controlling the initial frontend toggle state per tool.
- **FR-002a**: By default, Tier 1 tools (perplexity_search, perplexity_ask) MUST be enabled by default in the frontend. Tier 2 tools (perplexity_research, perplexity_reason) MUST be visible but disabled by default. Tavily web_search MUST be visible but disabled by default. End users can override these defaults per session via frontend toggles.
- **FR-003**: System MUST support two web search providers simultaneously: Perplexity and Tavily.
- **FR-004**: System MUST allow administrators to configure which provider serves as the default web search and which serves as the fallback, via configuration only (no code changes).
- **FR-005**: System MUST silently disable all Perplexity tools when the Perplexity API key is not configured, without affecting system startup or other tools.
- **FR-006**: All search tools MUST return results that include source URLs and content suitable for citation in the agent's responses.
- **FR-007**: Search tools MUST be callable by any supported agent model (the tools are model-agnostic).
- **FR-008**: System MUST share a single connection pool across all Perplexity search tools for efficient resource usage.
- **FR-009**: The Perplexity API key MUST be stored and managed as a secret, consistent with how other service credentials are handled in the system.
- **FR-010**: System MUST NOT require any new external dependencies, additional containers, or runtime environments beyond what already exists.
- **FR-011**: Each tool invocation MUST include appropriate error handling: authentication errors, timeouts, and service unavailability MUST produce clear, actionable error messages.
- **FR-012**: The four Perplexity tools MUST follow the same registration pattern as existing tools in the system, appearing in the tool discovery endpoint and being passed via request payload.

### Key Entities

- **Search Provider**: A web search service (Perplexity, Tavily) with its own credentials, configuration, and set of available tools. Each provider can be designated as default or fallback.
- **Search Tool**: A specific search capability (quick search, ask, deep research, reasoning) that maps to a provider's model. Each tool has its own name, description, toggle, and behavioral characteristics.
- **Provider Configuration**: Settings controlling which provider is default, which tools are enabled, and credential references. Supports per-tool granularity.
- **Search Result**: The output of a tool invocation, containing source URLs, content snippets, and metadata suitable for agent citation.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Tool latency meets per-tier targets: quick search within 10 seconds, ask and reasoning within 30 seconds, deep research within 120 seconds.
- **SC-002**: All four search tool types return relevant, cited results for their respective query types (factual, explanatory, research, analytical).
- **SC-003**: An administrator can switch the default web search provider via a configuration change that takes effect on next system startup, with zero code changes.
- **SC-004**: When the Perplexity API key is absent, the system starts successfully and all non-Perplexity functionality operates normally — 100% backward compatibility.
- **SC-005**: Each search tool can be individually toggled on/off, and the change is reflected in the agent's available tool set on next startup.
- **SC-006**: No new infrastructure components (containers, runtimes, sidecars) are required for deployment.
- **SC-007**: All four Perplexity tools are discoverable via the existing tool discovery mechanism alongside existing tools.

## Assumptions

- **Provider preference is configuration-based, not automatic failover**: "Default" and "fallback" refer to which provider is used by configuration preference. If the default provider's tool invocation fails at runtime, the agent may choose to communicate the error rather than automatically switching to the fallback provider. Automatic failover (retrying with Tavily when Perplexity fails) is out of scope unless explicitly requested.
- **Tool selection follows a two-tier model**: Tier 1 tools (perplexity_search, perplexity_ask) are enabled by default — the agent LLM autonomously selects between them based on query complexity. Tier 2 tools (perplexity_research, perplexity_reason) are visible but disabled by default — the end user must explicitly enable them in the frontend for their session. This prevents the agent from autonomously triggering expensive, slow operations (deep research can take 1-2 minutes). Tavily's web_search is visible but disabled by default as a fallback option.
- **Perplexity API access is via a single API key**: One key authenticates all four tool types. No per-tool credentials are needed.
- **Search result format follows existing patterns**: Results are returned in the same structure as existing web search tools, ensuring consistency for the agent's answer generation.
- **Configuration changes require restart**: Tool enablement changes take effect on system restart, not hot-reloaded at runtime.

## Out of Scope

- Automatic failover between providers at runtime (retrying with Tavily when Perplexity fails)
- Per-user or per-request provider selection (all users share the same configured default)
- Streaming of intermediate search results during deep research
- Usage tracking, cost allocation, or billing dashboards for Perplexity API consumption
- Caching of search results across requests
