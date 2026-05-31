# Documentation Index

Docs for **LangGraph Retrieval Agents** (a.k.a. *Thinky*), grouped by purpose.

```mermaid
%%{init: {'theme': 'base'}}%%
flowchart LR
    Reader([You are here]) --> Start{What do you need?}

    Start -->|"Run it locally"| GS[Getting Started]
    Start -->|"Understand the design"| AR[Architecture]
    Start -->|"Add a feature / follow conventions"| BP[Best Practices]
    Start -->|"Monitor or debug prod"| OB[Observability]
    Start -->|"Evaluate quality"| EV[Evaluation]

    classDef bucket fill:#eef5ff,stroke:#2563eb,color:#0b3a82,stroke-width:1.5px;
    class GS,AR,BP,OB,EV bucket;
```

---

## [`getting-started/`](getting-started/) — Install, run, onboard

| Doc | When to read |
| --- | --- |
| [`quickstart.md`](getting-started/quickstart.md) | First 10 minutes — run the agent locally against a mock or real KB. |
| [`local-docker-setup.md`](getting-started/local-docker-setup.md) | Spin up the full Ignition stack (agent + KB + Phoenix + Postgres) on one machine. |
| [`speckit-setup.md`](getting-started/speckit-setup.md) | Enable `/specify`, `/plan`, `/tasks`, `/implement` in Cursor/Claude Code. |

## [`architecture/`](architecture/) — How the system is designed

| Doc | Scope |
| --- | --- |
| [`overview.md`](architecture/overview.md) | **Primary reference.** Lean ReAct graph, gate → agent → reflect → tools → finalize → judge. |
| [`top-level-ignition.md`](architecture/top-level-ignition.md) | Platform-wide 3-layer Mermaid (GlassBox / Thinky / DeepBE). |
| [`deep-ignition.md`](architecture/deep-ignition.md) | Component-level Mermaid across every service. |
| [`repo-topology.md`](architecture/repo-topology.md) | Local integration topology on the `ignition-net` Docker network. |
| [`instance-metadata.md`](architecture/instance-metadata.md) | AKB metadata cache — design decisions, refresh semantics, proxy auth. |

## [`observability/`](observability/) — Traces, metrics, analytics

| Doc | Scope |
| --- | --- |
| [`agent-execution-meta.md`](observability/agent-execution-meta.md) | Backend field reference — every metric that travels to the frontend / Phoenix. |
| [`evaluation-guide.md`](observability/evaluation-guide.md) | Full tracing + evaluation platform: Phoenix setup, evaluators, quality monitoring. |
| [`platform-diagrams.md`](observability/platform-diagrams.md) | Visual companion to the evaluation guide — same content, different angle. |
| [`conversational-intent.md`](observability/conversational-intent.md) | How the gate classifies conversational vs knowledge intent. |
| [`dashboard-contract.md`](observability/dashboard-contract.md) | API contract for analytics dashboards. |

## [`evaluation/`](evaluation/) — RAG quality evaluation

| Doc | Scope |
| --- | --- |
| [`evaluation-logic.md`](evaluation/evaluation-logic.md) | Evaluators, metrics, CLI reference. |
| [`pipeline-usage.md`](evaluation/pipeline-usage.md) | End-to-end batch evaluation pipeline guide. |

## [`best-practices/`](best-practices/) — Conventions we follow

| Doc | Topic |
| --- | --- |
| [`langgraph.md`](best-practices/langgraph.md) | StateGraph, `Command` routing, reducers, checkpointers. |
| [`phoenix.md`](best-practices/phoenix.md) | Auto-instrumentation, decorators, span naming. |
| [`copilotkit.md`](best-practices/copilotkit.md) | AG-UI protocol + CopilotKit frontend integration. |
| [`ag-ui.md`](best-practices/ag-ui.md) | AG-UI protocol message contracts, streaming events. |

---

## Where are latency snapshots?

Latency analyses are **no longer stored in `docs/`**. They are generated automatically next to each evaluation run under [`tests/golden/results/<timestamp>/latency_analysis.md`](../tests/golden/results/) as part of [`make per-surface-eval-matrix`](../Makefile) (or standalone via `make latency-analysis`). Each report is self-contained — deterministic stats + an LLM-generated executive narrative — tied to the exact dataset it was measured against.

| You want… | Run |
| --- | --- |
| A fresh end-to-end measurement (matrix + rubric + latency) | `make per-surface-eval-matrix` |
| A latency report on an existing run | `make latency-analysis EVAL_RUN=<timestamp>` |

---

## Conventions

- **Folder names** — lowercase, kebab-case (`best-practices`, `getting-started`).
- **File names** — lowercase, kebab-case, no dated suffixes (dated artefacts belong next to the dataset they describe, not here).
- **Mermaid labels** — always single-line; multi-line context belongs in an adjacent Markdown table (avoids renderer inconsistencies).
- **Cross-links** — relative paths inside `docs/`, so the whole tree is portable.

For the top-level repo README and Claude guide, see [`../README.md`](../README.md) and [`../CLAUDE.md`](../CLAUDE.md).
