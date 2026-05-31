# Implementation Plan: RAG Evaluation Pipeline

**Branch**: `001-rag-evaluation-pipeline` | **Date**: 2026-02-11 | **Spec**: [spec.md](spec.md)
**Input**: Feature specification from `/specs/001-rag-evaluation-pipeline/spec.md`

**Note**: This template is filled in by the `/speckit.plan` command. See `.specify/templates/commands/plan.md` for the execution workflow.

## Summary

Build an automated RAG quality measurement system using Arize Phoenix LLM-as-Judge evaluators and RAGAS metrics, plus a synthetic golden dataset generation and curation workflow. The system will fetch traces from Phoenix, run configurable evaluators asynchronously, log results back as annotations, and support offline dataset creation for systematic testing.

## Technical Context

**Language/Version**: Python 3.13 (existing project uses `requires-python = ">=3.13"`)
**Primary Dependencies**:
- `arize-phoenix>=12.0.0` (existing observability dependency)
- `arize-phoenix-client` (for traces/datasets API)
- `phoenix-evals` (for LLM-as-Judge evaluators)
- `ragas>=0.4.0` (for RAGAS metrics and TestsetGenerator)
- `litellm>=1.50.0` (existing LLM interface)
- `instructor>=1.14.4` (existing structured output)

**Storage**: JSON Lines (.jsonl) files for silver/gold datasets; Phoenix for evaluation results
**Testing**: pytest + pytest-asyncio (existing patterns in tests/unit, tests/integration)
**Target Platform**: Linux server (existing deployment target)
**Project Type**: Single project - extends existing `src/retrieval_agent/` structure
**Performance Goals**: Process 100 traces in under 5 minutes with 10 concurrent evaluations
**Constraints**: Async-first design; graceful degradation on individual failures; Phoenix as sole store for eval results
**Scale/Scope**: ~200 synthetic samples generated; ~150 curated gold samples; daily batch evaluation runs

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

The project constitution is a template and has not been configured with specific rules.
Proceeding with standard best practices:
- [x] Follow existing code patterns in `src/retrieval_agent/`
- [x] Use Result pattern for error handling (existing in `core/types.py`)
- [x] CLI scripts follow existing `scripts/` patterns (argparse, rich console)
- [x] Tests follow existing structure (unit/integration/smoke)
- [x] Async-first design (consistent with existing LangGraph nodes)

## Project Structure

### Documentation (this feature)

```text
specs/001-rag-evaluation-pipeline/
├── plan.md              # This file
├── research.md          # Phase 0 output
├── data-model.md        # Phase 1 output
├── quickstart.md        # Phase 1 output
├── contracts/           # Phase 1 output (internal APIs, not REST)
└── tasks.md             # Phase 2 output (/speckit.tasks command)
```

### Source Code (repository root)

```text
src/retrieval_agent/
├── evaluation/                    # NEW: Evaluation module
│   ├── __init__.py
│   ├── evaluators/               # LLM-as-Judge evaluator wrappers
│   │   ├── __init__.py
│   │   ├── factory.py            # EvaluatorFactory for Phoenix evaluators
│   │   ├── hallucination.py      # HallucinationEvaluator wrapper
│   │   ├── qa.py                 # QAEvaluator wrapper
│   │   └── relevance.py          # RelevanceEvaluator wrapper
│   ├── metrics/                  # RAGAS metric wrappers
│   │   ├── __init__.py
│   │   ├── faithfulness.py
│   │   ├── answer_relevancy.py
│   │   ├── context_precision.py
│   │   └── context_recall.py
│   ├── batch_runner.py           # Async batch evaluation runner
│   ├── trace_fetcher.py          # Phoenix trace query wrapper
│   └── result_logger.py          # Log results back to Phoenix
├── datasets/                      # NEW: Golden dataset module
│   ├── __init__.py
│   ├── generator.py              # RAGAS TestsetGenerator wrapper
│   ├── curator.py                # Silver→Gold curation logic
│   ├── storage.py                # JSONL read/write utilities
│   └── phoenix_uploader.py       # Upload to Phoenix datasets API
├── observability/
│   └── scoring.py                # EXISTING: extend with batch eval support
└── core/
    └── types.py                  # EXISTING: add evaluation result types

scripts/
├── run_batch_evaluation.py       # NEW: CLI for batch evaluation
├── generate_synthetic_dataset.py # NEW: CLI for dataset generation
├── curate_dataset.py             # NEW: CLI for interactive curation
└── upload_dataset_to_phoenix.py  # NEW: CLI for Phoenix upload

tests/
├── unit/
│   └── evaluation/               # NEW: Unit tests for evaluation module
│       ├── test_evaluators.py
│       ├── test_metrics.py
│       └── test_batch_runner.py
├── integration/
│   └── evaluation/               # NEW: Integration tests
│       ├── test_phoenix_integration.py
│       └── test_ragas_integration.py
└── smoke/
    └── test_evaluation_smoke.py  # NEW: Real LLM evaluation tests
```

**Structure Decision**: Extends existing single-project structure with two new modules (`evaluation/` and `datasets/`) plus four CLI scripts. This follows the existing pattern where `scripts/` contains standalone CLI tools and `src/retrieval_agent/` contains reusable library code.

## Complexity Tracking

No constitution violations identified. The design follows existing patterns:
- New modules mirror existing structure (`evaluation/` parallels `generation/`, `fusion/`)
- CLI scripts follow `scripts/chat.py` pattern (argparse, rich, async)
- No new abstractions beyond existing Result pattern

## Dependencies to Add

```toml
# In pyproject.toml [project.optional-dependencies]
evaluation = [
    "arize-phoenix-client>=1.0.0",    # Phoenix REST API client
    "phoenix-evals>=0.5.0",           # LLM-as-Judge evaluators
    "ragas>=0.4.0",                   # RAGAS metrics and testset generation
]
```

## Risk Assessment

| Risk | Mitigation |
|------|------------|
| RAGAS API changes (v0.4 still evolving) | Pin specific version; wrap in adapter classes |
| Phoenix evaluator rate limits | Configurable concurrency; exponential backoff |
| LLM costs for batch evaluation | Default to smaller model (gpt-4o-mini); cost tracking in logs |
| Large trace volumes | Pagination in trace fetcher; time-window filtering |

## Next Steps

1. Generate `research.md` - resolve any remaining technical unknowns
2. Generate `data-model.md` - define evaluation and dataset entities
3. Generate `contracts/` - internal API contracts for modules
4. Generate `quickstart.md` - developer onboarding guide
5. Run `/speckit.tasks` to generate implementation tasks
