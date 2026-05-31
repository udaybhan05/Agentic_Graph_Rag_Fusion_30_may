# Implementation Plan: Observability & Evaluation Platform

**Branch**: `007-observability-eval-platform` | **Date**: 2026-04-03 | **Spec**: [spec.md](spec.md)
**Input**: Feature specification from `/specs/007-observability-eval-platform/spec.md`

## Summary

Build a production-ready observability and evaluation platform that adds online evaluation after each synchronous query, separates agent and evaluation traces into distinct Phoenix projects, enriches traces with structured metadata (model version, feature flags, tool sequence, config hashes), formalizes deployment quality gates in CI/CD, and introduces versioned golden datasets. The approach leverages the existing evaluation infrastructure (EvaluatorFactory, MetricFactory, ResultLogger, RAGSample) and observability primitives (suppress_tracing, set_span_attributes, add_node_attributes) to minimize new abstractions. Everything is controlled by configuration and environment variables — no environment-specific code.

## Technical Context

**Language/Version**: Python 3.13+ (`requires-python = ">=3.13"`)
**Primary Dependencies**: FastAPI 0.115+, LangGraph 1.0+, LiteLLM 1.50+, Instructor 1.14+, arize-phoenix 12.0+, arize-phoenix-evals 0.5+, arize-phoenix-client 1.0+, RAGAS 0.4+, httpx 0.27+, structlog 24.0+, Pydantic 2.0+, pydantic-settings 2.0+
**Storage**: Phoenix (traces + annotations), GCS (golden datasets), PostgreSQL/SQLite/Memory (checkpoints — unchanged)
**Testing**: pytest 8.0+ with pytest-asyncio 0.24+, respx 0.21+ (HTTP mocking), asyncio_mode="auto"
**Target Platform**: Linux server (GKE), macOS (local dev) — identical behavior via env vars
**Project Type**: Single Python package (`src/retrieval_agent/`)
**Performance Goals**: Background eval completes within 15 seconds; zero impact on user response latency; quality gates complete within 5 minutes for 15-query golden suite
**Constraints**: Background eval must not affect user response time or status; eval LLM calls must not appear in agent trace project; no environment-specific code
**Scale/Scope**: Typical query load on GKE with configurable sampling (0.0-1.0); concurrency bounded at 3 eval LLM calls per query

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

The project constitution contains placeholder principles (not yet ratified). No specific gates are defined. The plan proceeds with the project's established conventions:

- **Existing patterns**: Follow Result pattern, structured logging, Pydantic config, LangGraph node conventions
- **Testing**: Unit tests for new modules; integration tests for end-to-end online eval flow
- **Observability**: Use existing Phoenix auto-instrumentation and decorator patterns
- **Configuration**: Extend existing Pydantic settings hierarchy (env vars → YAML → defaults)

**Gate status**: PASS (no constitution violations — constitution is unratified template)

## Project Structure

### Documentation (this feature)

```text
specs/007-observability-eval-platform/
├── spec.md              # Feature specification
├── plan.md              # This file
├── research.md          # Phase 0: research findings
├── data-model.md        # Phase 1: data model
├── quickstart.md        # Phase 1: developer quickstart
├── contracts/           # Phase 1: API contracts
│   └── online-eval-config.md
└── tasks.md             # Phase 2: task breakdown (via /speckit.tasks)
```

### Source Code (repository root)

```text
src/retrieval_agent/
├── evaluation/
│   ├── online.py                    # NEW: Online eval orchestrator (FR-001 through FR-008)
│   ├── config.py                    # EXISTING: EvalSettings from evaluation.yaml (unchanged)
│   ├── data_model.py                # EXISTING: RAGSample, EvaluationResult (reused)
│   ├── result_logger.py             # EXISTING: ResultLogger (reused)
│   ├── evaluators/                  # EXISTING: Phoenix evaluators (reused)
│   └── metrics/                     # EXISTING: RAGAS metrics (reused)
├── api/routes/
│   └── query.py                     # MODIFIED: Add background eval trigger (~10 lines)
├── core/
│   └── config.py                    # MODIFIED: Add OnlineEvalConfig section
├── graph/nodes/
│   ├── agent.py                     # MODIFIED: Add model/param span attributes (FR-013, FR-017)
│   ├── finalize.py                  # MODIFIED: Add tool sequence + config hash attributes (FR-015, FR-016)
│   └── tool_node.py                 # MODIFIED: Add structured error reason attributes (FR-031)
├── graph/
│   └── retrieval_graph.py           # MODIFIED: Add feature flag attributes at compilation (FR-014)
└── observability/
    └── attributes.py                # MODIFIED: Add helpers for new attribute types

configs/
├── settings.yaml                    # MODIFIED: Add online_eval section
└── evaluation.yaml                  # EXISTING: acceptance_gates (unchanged)

scripts/
├── run_batch_evaluation.py          # MODIFIED: Set default project name for eval (1 line)
├── eval_full.py                     # MODIFIED: Set default project name for eval (1 line)
├── run_model_comparison.py          # MODIFIED: Set default project name for eval (1 line)
├── golden_query_suite.py            # MODIFIED: Support loading from JSONL files
├── upload_golden_to_gcs.py          # NEW: Upload golden datasets to GCS
└── download_golden_from_gcs.py      # NEW: Download golden datasets from GCS

data/golden/
└── gold-v1-e2e.jsonl                # NEW: Initial golden dataset (from existing 15 queries)

Makefile                             # MODIFIED: Add 'acceptance' target

tests/
├── unit/
│   ├── test_online_eval.py          # NEW: Online eval unit tests
│   ├── test_trace_metadata.py       # NEW: Trace metadata attribute tests
│   └── test_golden_dataset_loader.py # NEW: Golden dataset loading tests
└── integration/
    └── test_online_eval_e2e.py      # NEW: End-to-end online eval integration test
```

**Structure Decision**: Follows existing single-package layout (`src/retrieval_agent/`). Online evaluation lives in the existing `evaluation/` module as a new `online.py` file. No new top-level packages or directories beyond `data/golden/` for dataset files.

## Complexity Tracking

> No constitution violations to justify. The feature adds one new module (`online.py`), extends existing configuration, and modifies existing nodes with small attribute additions. All new code follows established patterns.
