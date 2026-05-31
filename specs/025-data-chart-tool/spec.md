# Feature Specification: Data Chart Tool and Chart Cost Tracking

**Feature Branch**: `025-data-chart-tool`  
**Created**: 2026-04-29  
**Status**: Draft  
**Input**: User description: "Add a new `data_chart` utility tool alongside `mermaid_chart`, register it in the LRA tool system, integrate chart-tool cost tracking through the existing Spec 022 cost pipeline for both chart tools, and add unit, routing golden, and live AG-UI coverage. Recon source: `docs/recharts-recon.md`. Jira sub-tasks: AI-623 through AI-628 under AI-130."

## Background

Glassbox FE is migrating numeric data visualizations to Recharts. The backend must expose a chart-producing utility tool for numeric/data-chart requests while preserving the existing Mermaid-based chart tool for structural diagrams such as flowcharts, sequences, mindmaps, and architecture/process diagrams.

The implementation recon is captured in `docs/recharts-recon.md` and is the source of truth for current codebase behavior, registration surfaces, cost-flow behavior, and test conventions. This specification covers the user-observable behavior and acceptance boundaries; implementation details remain in the recon and will be expanded in the planning phase.

## Decisions and Coordination Notes

- The new chart capability is a utility tool, mirroring the existing Mermaid chart capability.
- The default generation model remains the currently configured lightweight chart-generation model.
- Structured chart payload keys use snake_case for consistency with existing backend utility-tool outputs.
- Cost tracking is in scope for both chart capabilities: the new data-chart tool from day one and the existing Mermaid chart tool as a retrofit.
- Data-chart output is returned in a fenced `data-chart` block containing JSON.
- The new tool is feature-flagged off by default and can be enabled through tool configuration.
- Composed charts use an `axis` value on each series to distinguish left and right axes unless frontend review later requires a different representation.
- Routing goldens are stored as YAML datasets with static pytest checks unless the team later unifies golden execution under a different runner.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Produce numeric charts from conversational requests (Priority: P1)

A user asks the agent to visualize numeric or categorical data, such as revenue over time, market share by region, or vendor scores across attributes. The system selects the data-chart capability and returns a structured chart result that the frontend can render as a Recharts visualization.

**Why this priority**: This is the primary user-facing outcome of the Recharts migration. Without a reliable data-chart capability, numeric chart requests continue to be routed to a structural diagram tool that is not designed for data visualization.

**Independent Test**: Ask for each supported chart family using representative numeric data. Verify the data-chart capability is selected, the returned payload is valid, and the chart result passes validation before being returned.

**Acceptance Scenarios**:

1. **Given** a request to "plot monthly revenue for the last 12 months", **When** the agent chooses a tool, **Then** it selects the data-chart capability and returns a valid line chart payload.
2. **Given** a request to "compare Q1/Q2/Q3/Q4 headcount by department", **When** the agent chooses a tool, **Then** it selects the data-chart capability and returns a valid bar chart payload.
3. **Given** a request to "show market share by region", **When** the agent chooses a tool, **Then** it selects the data-chart capability and returns a valid pie chart payload with an acceptable number of slices.
4. **Given** a request to "show revenue bars with a growth-rate line", **When** the chart includes multiple measures, **Then** it returns a composed chart whose series explicitly identify their axis.

---

### User Story 2 - Preserve Mermaid diagrams for structural requests (Priority: P1)

A user asks for a structural diagram, such as a deployment flow, authentication sequence, or role relationship map. The system continues to select the Mermaid chart capability and returns Mermaid output without being confused by the presence of the new data-chart capability.

**Why this priority**: Adding a second chart tool introduces routing risk. Structural diagram behavior is already shipped and must not regress.

**Independent Test**: Run structural diagram prompts through the agent with both chart capabilities enabled. Verify that Mermaid is selected and existing Mermaid validation/output behavior remains unchanged.

**Acceptance Scenarios**:

1. **Given** a request to "draw the deployment flow from commit to prod", **When** the agent chooses a tool, **Then** it selects the Mermaid chart capability.
2. **Given** a request to "show the user authentication sequence", **When** the agent chooses a tool, **Then** it selects the Mermaid chart capability and returns sequence-diagram output.
3. **Given** an existing Mermaid golden scenario, **When** the chart-tool changes are present, **Then** the Mermaid result continues to validate with zero regression.

---

### User Story 3 - Operators and users can see chart LLM cost attribution (Priority: P1)

Every internal LLM attempt made by either chart capability contributes to the existing per-request cost breakdown. This includes successful first attempts and retry attempts that consume tokens but fail validation. Cost entries are visible through the same user-facing metadata, observability attributes, and persistence surfaces already used by the cost-tracking foundation.

**Why this priority**: Numeric chart generation adds a new internal LLM path. If that path is not captured, cost reporting undercounts chart-heavy conversations and observability becomes misleading.

**Independent Test**: Invoke both chart capabilities, including one request that triggers a retry. Verify each LLM attempt produces a cost line item with model, provider, tool name, token counts, and USD cost.

**Acceptance Scenarios**:

1. **Given** a successful data-chart generation, **When** the request completes, **Then** the request cost breakdown contains a line item attributed to the data-chart capability.
2. **Given** a successful Mermaid chart generation, **When** the request completes, **Then** the request cost breakdown contains a line item attributed to the Mermaid chart capability.
3. **Given** a chart generation that fails validation and retries, **When** the request completes, **Then** both the failed attempt and the successful retry are represented in the cost breakdown.
4. **Given** cost persistence or observability storage is temporarily unavailable, **When** a chart request completes, **Then** the user-facing answer is not failed solely because cost recording could not persist.

---

### User Story 4 - Roll out the new chart capability safely (Priority: P2)

The new data-chart capability can be disabled by configuration while the implementation ships. When disabled, it is invisible to the agent's tool choices and prompt guidance. When enabled, it appears in both native tool selection and prompt-level tool guidance.

**Why this priority**: Feature-flagged rollout allows the backend implementation to land without forcing immediate frontend rendering or routing exposure.

**Independent Test**: Toggle the data-chart configuration off and on. Verify that disabled means absent from tool selection and guidance, while enabled means present and callable.

**Acceptance Scenarios**:

1. **Given** data-chart is disabled, **When** the agent prepares available tools, **Then** data-chart is absent from the selectable tool list and prompt guidance.
2. **Given** data-chart is enabled, **When** the agent prepares available tools, **Then** data-chart is present with routing guidance.
3. **Given** data-chart is disabled, **When** a numeric chart request is submitted, **Then** the system does not attempt to call a disabled tool.

---

### Edge Cases

- **Unsupported chart request**: If the user asks for a chart type outside the supported set, the system returns a clear chart-generation error rather than emitting invalid chart JSON.
- **Missing x-axis key**: If generated chart data lacks the declared x-axis key, validation fails and the system retries with the validation reason.
- **Missing series key**: If a declared series key is absent from any data row, validation fails and the system retries with the validation reason.
- **Non-numeric series value**: If a series value is not numeric after sanitisation, validation fails and the system retries or returns an error.
- **Oversized pie chart**: If a pie chart would contain more than seven slices, validation fails or the system chooses a more appropriate chart type.
- **Invalid value format**: If a value-format hint is malformed, validation fails and the system retries or returns a clear error.
- **Ambiguous chart intent**: If a prompt could reasonably be either a structural diagram or data chart, routing guidance and goldens define the expected behavior; numeric-series requests prefer data-chart, process/relationship requests prefer Mermaid.
- **Retry exhaustion**: If all chart-generation attempts fail validation, the tool returns an error payload rather than malformed fenced output.
- **Feature flag disabled**: If data-chart is disabled, it must not appear in agent routing surfaces.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: The system MUST provide a data-chart capability for numeric/categorical visualization requests distinct from the existing structural-diagram capability.
- **FR-002**: The data-chart capability MUST support bar, line, area, pie, scatter, radar, and composed chart families.
- **FR-003**: Every successful data-chart result MUST include chart type, title, data records, x-axis key, one or more series definitions, and display options sufficient for frontend rendering.
- **FR-004**: Every successful data-chart result MUST be returned in a fenced `data-chart` block containing valid JSON.
- **FR-005**: Data-chart payloads MUST use snake_case keys.
- **FR-006**: Series definitions for composed charts MUST support explicit left/right axis assignment.
- **FR-007**: The data-chart capability MUST validate generated chart payloads before returning them to the agent.
- **FR-008**: Validation MUST reject unsupported chart types, empty data, missing x-axis keys, missing series keys in rows, non-numeric series values, oversized pie charts, and invalid value-format hints.
- **FR-009**: The data-chart capability MUST sanitise generated payloads by removing markdown fencing, trimming string fields, and converting numeric-looking values into numeric values before validation.
- **FR-010**: When validation fails, the system MUST retry generation with the validation errors included as corrective context, up to the configured maximum attempts.
- **FR-011**: When all validation attempts fail, the data-chart capability MUST return a structured error instead of malformed chart output.
- **FR-012**: The existing Mermaid chart capability MUST continue to serve structural diagram requests and MUST NOT be replaced by the new data-chart capability.
- **FR-013**: The data-chart capability MUST be disabled by default and controllable by the existing tool configuration mechanism.
- **FR-014**: When data-chart is disabled, it MUST be absent from native tool selection and prompt-level tool guidance.
- **FR-015**: When data-chart is enabled, it MUST be selectable by the agent and represented in prompt-level routing guidance.
- **FR-016**: Routing guidance MUST distinguish numeric/data visualization requests from structural/process/relationship diagram requests.
- **FR-017**: Every internal LLM attempt made by the data-chart capability MUST emit a cost entry into the existing per-request cost pipeline.
- **FR-018**: Every internal LLM attempt made by the Mermaid chart capability MUST emit a cost entry into the existing per-request cost pipeline.
- **FR-019**: Cost entries for chart capabilities MUST include provider, model, tool name, input token count, output token count, USD cost, and cost source when available.
- **FR-020**: Retry attempts that fail validation MUST still be represented in cost tracking, because they consume LLM tokens.
- **FR-021**: Chart-tool cost entries MUST appear in the existing request cost breakdown visible to callers.
- **FR-022**: Chart-tool cost entries MUST be available through the existing observability and persistence surfaces used by request cost tracking.
- **FR-023**: Unit coverage MUST validate all supported data-chart families, validator branches, sanitisation behavior, retry behavior, and disabled-tool behavior.
- **FR-024**: Routing golden coverage MUST include positive data-chart cases, positive Mermaid cases, and regression cases where the wrong chart tool must not be selected.
- **FR-025**: Routing goldens MUST achieve at least a 90% pass rate.
- **FR-026**: Existing Mermaid chart coverage MUST show zero regression from the addition of data-chart and the cost-tracking retrofit.
- **FR-027**: Live integration coverage MUST exercise data-chart through the same agent-facing flow used by existing chart-tool integration tests.

### Key Entities

- **DataChartSpec**: A structured chart result for frontend rendering. Contains chart type, title, data records, x-axis key, series definitions, and chart display options.
- **ChartSeries**: A single measure to render from the chart data. Contains the data key, display label, optional color, and optional axis assignment for composed charts.
- **ChartOptions**: Rendering hints for the frontend, including stacking, grid, legend, value format, and y-domain behavior.
- **ChartValidationIssue**: A validation failure produced before output is returned, such as missing keys, invalid numeric values, or invalid formatting hints.
- **ChartCostEntry**: A cost line item emitted for each internal chart-generation attempt and later included in request-level cost reporting.
- **ChartRoutingGolden**: A test fixture that describes a user prompt, the expected chart tool, and expected chart or diagram classification.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Data-chart validates successfully for 100% of fixture cases across all seven supported chart families.
- **SC-002**: Routing goldens select the expected chart capability in at least 90% of cases.
- **SC-003**: Mermaid structural-diagram fixture results show zero regressions after data-chart is introduced.
- **SC-004**: 100% of successful data-chart invocations produce valid fenced JSON output.
- **SC-005**: 100% of chart-tool LLM attempts in test coverage emit a cost entry with model, provider, tool name, token counts, and USD cost fields populated or explicitly defaulted according to existing cost behavior.
- **SC-006**: With data-chart disabled, 100% of tests confirm it is absent from selectable tool and prompt-guidance surfaces.
- **SC-007**: Live integration coverage completes without event-stream failure and confirms data-chart can be selected for a numeric chart request.
- **SC-008**: No user-facing chart request fails solely because cost recording or cost persistence is unavailable.

## Assumptions

- Frontend Recharts rendering is handled outside this feature; this feature only provides validated fenced chart data.
- Proxy/backend gateway changes are not required.
- Mermaid pie/composed-chart deprecation is out of scope for this phase.
- The existing structural diagram capability remains the correct surface for flowcharts, sequences, mindmaps, and relationship diagrams.
- The existing request-cost pipeline is the appropriate destination for chart-tool LLM costs.
- The feature can ship with data-chart disabled by default and be enabled after downstream readiness is confirmed.
- Composed chart secondary-axis representation uses per-series `axis: "left" | "right"` unless frontend review requires a later additive change.
- Golden fixtures use YAML under the existing golden dataset area with pytest static validation unless the team standardizes another runner before implementation begins.
