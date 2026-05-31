#!/usr/bin/env python3
"""Run RAG experiments using Phoenix Experiments framework.

Uses Phoenix's built-in experiment system to:
- Run tasks against the gold dataset
- Evaluate outputs with LLM-as-judge evaluators
- Store results in Phoenix for comparison

Usage:
    uv run python scripts/run_experiment.py
    uv run python scripts/run_experiment.py --dataset gold-dataset-2026-02-12
    uv run python scripts/run_experiment.py --dry-run
"""

import argparse
import os
import re
import sys

import httpx
import structlog
from dotenv import load_dotenv
from phoenix.client import Client
from rich.console import Console

logger = structlog.get_logger()

from retrieval_agent.evaluation.config import get_eval_settings

# Load environment variables
load_dotenv()
if os.environ.get("GOOGLE_CLOUD_PROJECT") and not os.environ.get("VERTEXAI_PROJECT"):
    os.environ["VERTEXAI_PROJECT"] = os.environ["GOOGLE_CLOUD_PROJECT"]
if os.environ.get("GOOGLE_CLOUD_LOCATION") and not os.environ.get("VERTEXAI_LOCATION"):
    os.environ["VERTEXAI_LOCATION"] = os.environ["GOOGLE_CLOUD_LOCATION"]

console = Console()

# Configuration
RAG_AGENT_URL = os.environ.get("RAG_AGENT_URL", "http://localhost:8005")
PHOENIX_URL = os.environ.get(
    "OBSERVABILITY__ENDPOINT", "http://localhost:6006"
).replace("/v1/traces", "")


# =============================================================================
# TASK: Calls the RAG agent
# =============================================================================
def rag_task(input: dict) -> dict:  # noqa: A002 - Phoenix experiment API requires 'input'
    """Task that sends question to RAG agent.

    Args:
        input: Dataset example input with 'question' key.

    Returns:
        Dict with 'answer' and 'contexts' from RAG agent.
    """
    question = input.get("question", "")

    try:
        with httpx.Client(timeout=60.0) as client:
            response = client.post(
                f"{RAG_AGENT_URL}/api/internal/query",
                json={
                    "query": question,
                    "user_context": {"user_id": "experiment-runner"},
                },
            )
            response.raise_for_status()
            data = response.json()

            return {
                "answer": data.get("answer", ""),
                "contexts": data.get("sources", []),
                "tokens_used": data.get("tokens_used", 0),
            }
    except Exception as e:
        return {
            "answer": "",
            "contexts": [],
            "error": str(e),
        }


# =============================================================================
# EVALUATORS: Assess the outputs
# =============================================================================
def has_answer(output: dict) -> bool:
    """Check if RAG returned a non-empty answer."""
    return bool(output.get("answer", "").strip())


def no_error(output: dict) -> bool:
    """Check if RAG completed without error."""
    return "error" not in output


def answer_length(output: dict) -> int:
    """Return answer length in characters."""
    return len(output.get("answer", ""))


def answer_similarity(output: dict, expected: dict) -> float:
    """LLM-as-judge evaluator comparing answer to expected.

    Uses Gemini to score semantic similarity between
    the RAG answer and the expected answer.
    """
    import litellm

    actual_answer = output.get("answer", "")
    expected_answer = expected.get("expected_answer", "")

    if not actual_answer or not expected_answer:
        return 0.0

    prompt = f"""Compare the following two answers and rate their semantic similarity on a scale of 0.0 to 1.0.

ACTUAL ANSWER:
{actual_answer[:1000]}

EXPECTED ANSWER:
{expected_answer[:1000]}

Consider:
- Do they convey the same key information?
- Are the facts consistent?
- Is the meaning similar even if wording differs?

Return ONLY a number between 0.0 and 1.0, nothing else."""

    try:
        response = litellm.completion(
            model=get_eval_settings().pipeline.model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.0,
        )
        score_text = response.choices[0].message.content.strip()
        match = re.search(r"(\d+\.?\d*)", score_text)
        return float(match.group(1)) if match else 0.0
    except Exception as e:
        logger.warning("answer_similarity_failed", error=str(e))
        return 0.0


def factual_correctness(output: dict, expected: dict) -> float:
    """LLM evaluator for factual correctness."""
    import litellm

    actual_answer = output.get("answer", "")
    expected_answer = expected.get("expected_answer", "")

    if not actual_answer:
        return 0.0

    prompt = f"""Evaluate if the ACTUAL ANSWER is factually correct based on the EXPECTED ANSWER.

ACTUAL ANSWER:
{actual_answer[:1000]}

EXPECTED ANSWER (ground truth):
{expected_answer[:1000]}

Score from 0.0 to 1.0:
- 1.0: All facts in actual answer are correct
- 0.5: Some facts correct, some missing or wrong
- 0.0: Major factual errors or contradictions

Return ONLY a number between 0.0 and 1.0."""

    try:
        response = litellm.completion(
            model=get_eval_settings().pipeline.model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.0,
        )
        score_text = response.choices[0].message.content.strip()
        match = re.search(r"(\d+\.?\d*)", score_text)
        return float(match.group(1)) if match else 0.0
    except Exception as e:
        logger.warning("factual_correctness_failed", error=str(e))
        return 0.0


def parse_args() -> argparse.Namespace:
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(
        description="Run RAG experiment using Phoenix",
    )

    parser.add_argument(
        "--dataset",
        type=str,
        default="gold-dataset-2026-02-12",
        help="Phoenix dataset name",
    )

    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run on 1 sample only (for testing)",
    )

    parser.add_argument(
        "--experiment-name",
        type=str,
        default=None,
        help="Custom experiment name",
    )

    return parser.parse_args()


def main() -> int:
    """Main entry point."""
    args = parse_args()

    console.print("\n[bold blue]Phoenix RAG Experiment[/bold blue]")
    console.print(f"Dataset: {args.dataset}")
    console.print(f"RAG Agent: {RAG_AGENT_URL}")
    console.print(f"Phoenix: {PHOENIX_URL}")
    console.print()

    # Initialize Phoenix client
    client = Client(base_url=PHOENIX_URL)

    # Get dataset from Phoenix
    try:
        dataset = client.datasets.get_dataset(dataset=args.dataset)
        console.print(f"[green]Loaded dataset: {dataset.name}[/green]")
    except Exception as e:
        console.print(f"[red]Failed to load dataset: {e}[/red]")
        console.print("Available datasets:")
        for d in client.datasets.list():
            console.print(f"  - {d['name']}")
        return 1

    # Define evaluators
    evaluators = [
        has_answer,
        no_error,
        answer_length,
        answer_similarity,
        factual_correctness,
    ]

    console.print("\n[bold]Running experiment...[/bold]")
    console.print(f"Evaluators: {[e.__name__ if hasattr(e, '__name__') else str(e) for e in evaluators]}")

    # Run experiment
    try:
        experiment = client.experiments.run_experiment(
            dataset=dataset,
            task=rag_task,
            evaluators=evaluators,
            experiment_name=args.experiment_name,
            dry_run=1 if args.dry_run else False,
        )

        console.print("\n[bold green]Experiment complete![/bold green]")
        console.print(f"Experiment ID: {experiment.id if hasattr(experiment, 'id') else 'N/A'}")
        console.print(f"\nView results at: {PHOENIX_URL}/experiments")

        return 0

    except Exception as e:
        console.print(f"[red]Experiment failed: {e}[/red]")
        import traceback

        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
