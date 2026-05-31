---
paths:
  - "src/retrieval_agent/graph/**/*.py"
---

# Graph Node Conventions

- Signature: `async def node_name(state: RetrievalState, config: RunnableConfig) -> dict[str, Any]`
- State access: `state.get("key", default)` — never mutate state directly
- Return: dict of updates — LangGraph merges with current state via reducers
- Message types: `AIMessage`, `HumanMessage`, `ToolMessage` from `langchain_core.messages`
- Tool calls: check `isinstance(msg, AIMessage) and msg.tool_calls`
- Iteration budget: enforced by `should_continue` in `retrieval_graph.py` (max 3 productive tool rounds)
- Observability: use `add_node_attributes()` for span KPIs, `capture_current_span()` at node entry
- State types: `RetrievalState` (internal, full) and `PublicState` (output_schema, curated subset)
