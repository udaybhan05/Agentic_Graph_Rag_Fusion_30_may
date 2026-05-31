#!/usr/bin/env python3
"""LLM-assisted dataset curation using Gemini 2.5 Pro.

Automatically curates silver dataset by:
- Detecting and removing duplicate/similar questions
- Scoring quality (0-1)
- Categorizing questions
- Fixing difficulty labels
- Flagging issues

Usage:
    uv run python scripts/curate_dataset_llm.py
    uv run python scripts/curate_dataset_llm.py --silver data/silver/generated.jsonl
    uv run python scripts/curate_dataset_llm.py --threshold 0.7
"""

import argparse
import asyncio
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import litellm
from dotenv import load_dotenv
from pydantic import BaseModel, Field
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.table import Table

# Load environment variables
load_dotenv()
if os.environ.get("GOOGLE_CLOUD_PROJECT") and not os.environ.get("VERTEXAI_PROJECT"):
    os.environ["VERTEXAI_PROJECT"] = os.environ["GOOGLE_CLOUD_PROJECT"]
if os.environ.get("GOOGLE_CLOUD_LOCATION") and not os.environ.get("VERTEXAI_LOCATION"):
    os.environ["VERTEXAI_LOCATION"] = os.environ["GOOGLE_CLOUD_LOCATION"]

console = Console()

# Curation model - use a DIFFERENT model than generation for better evaluation
# Using Gemini 2.5 Pro (available in europe-west4)
CURATION_MODEL = "vertex_ai/gemini-2.5-pro"


class QualityAssessment(BaseModel):
    """LLM assessment of a Q&A pair."""

    quality_score: float = Field(
        ..., ge=0.0, le=1.0, description="Overall quality score (0=poor, 1=excellent)"
    )
    category: str = Field(
        ...,
        description="Question category: factual, reasoning, comparison, procedural, clarification, multi-hop",
    )
    difficulty: str = Field(
        ..., description="Actual difficulty: simple, medium, complex"
    )
    is_duplicate_of: str | None = Field(
        None, description="ID of similar question if this is a duplicate, else null"
    )
    issues: list[str] = Field(
        default_factory=list,
        description="List of issues found (e.g., 'vague question', 'answer too long')",
    )
    reasoning: str = Field(..., description="Brief explanation of the assessment")


class BatchAssessment(BaseModel):
    """Assessment of multiple Q&A pairs for duplicate detection."""

    assessments: list[QualityAssessment]


def load_silver_samples(path: Path) -> list[dict]:
    """Load samples from silver JSONL file."""
    samples = []
    with open(path) as f:
        for line in f:
            if line.strip():
                samples.append(json.loads(line))
    return samples


def save_gold_samples(samples: list[dict], path: Path) -> int:
    """Save curated samples to gold JSONL file, validated through GoldSample model."""
    from retrieval_agent.datasets.data_model import GoldSample

    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        for sample in samples:
            validated = GoldSample.model_validate(sample)
            f.write(validated.model_dump_json() + "\n")
    return len(samples)


async def assess_sample(
    sample: dict,
    all_questions: list[str],
    sample_ids: list[str],
    model: str = CURATION_MODEL,
) -> QualityAssessment:
    """Assess a single Q&A pair using LLM."""

    # Build context of other questions for duplicate detection
    other_questions = "\n".join(
        [
            f"- [{sid[:8]}] {q[:100]}..."
            for sid, q in zip(sample_ids, all_questions, strict=False)
            if sid != sample["id"]
        ][:20]  # Limit to 20 for context length
    )

    prompt = f"""You are a dataset quality assessor. Evaluate this Q&A pair for a RAG evaluation dataset.

## Q&A Pair to Assess
**Question:** {sample["question"]}

**Expected Answer:** {sample["expected_answer"][:500]}

**Current Difficulty Label:** {sample.get("difficulty", "unknown")}

## Other Questions in Dataset (check for duplicates)
{other_questions}

## Assessment Criteria

1. **Quality Score (0-1):**
   - 1.0: Clear question, accurate answer, good for evaluation
   - 0.7-0.9: Good but minor issues
   - 0.5-0.7: Usable but has problems
   - <0.5: Poor quality, should be rejected

2. **Category:** Choose ONE:
   - factual: Simple fact lookup
   - reasoning: Requires logical inference
   - comparison: Comparing two or more things
   - procedural: How-to or process questions
   - clarification: Asking for explanation
   - multi-hop: Requires combining multiple pieces of information

3. **Difficulty:** Based on actual complexity:
   - simple: Single fact, direct answer
   - medium: Requires some reasoning or multiple facts
   - complex: Multi-step reasoning, combining information

4. **Duplicate Detection:** If this question is essentially the same as another (just rephrased), provide that question's ID.

5. **Issues:** List any problems (e.g., "vague question", "answer doesn't match question", "too similar to other questions")

Respond with a JSON object matching this schema:
{{
    "quality_score": <float 0-1>,
    "category": "<category>",
    "difficulty": "<simple|medium|complex>",
    "is_duplicate_of": "<8-char ID or null>",
    "issues": ["<issue1>", "<issue2>"],
    "reasoning": "<brief explanation>"
}}"""

    try:
        response = await litellm.acompletion(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.0,
            response_format={"type": "json_object"},
        )

        content = response.choices[0].message.content
        data = json.loads(content)
        return QualityAssessment(**data)

    except Exception as e:
        console.print(f"[red]Error assessing sample {sample['id'][:8]}: {e}[/red]")
        # Return default assessment on error
        return QualityAssessment(
            quality_score=0.5,
            category="factual",
            difficulty="medium",
            is_duplicate_of=None,
            issues=["assessment_failed"],
            reasoning=f"Error during assessment: {str(e)[:100]}",
        )


async def curate_dataset(
    silver_path: Path,
    gold_path: Path,
    quality_threshold: float = 0.6,
    model: str = CURATION_MODEL,
    concurrency: int = 5,
) -> dict:
    """Curate silver dataset using LLM assessment."""

    console.print("\n[bold blue]LLM Dataset Curation[/bold blue]")
    console.print(f"Model: {model}")
    console.print(f"Quality threshold: {quality_threshold}")
    console.print(f"Silver: {silver_path}")
    console.print(f"Gold: {gold_path}\n")

    # Load samples
    samples = load_silver_samples(silver_path)
    console.print(f"Loaded {len(samples)} samples from silver dataset")

    # Prepare for duplicate detection
    all_questions = [s["question"] for s in samples]
    sample_ids = [s["id"] for s in samples]

    # Assess samples with progress bar
    assessments: list[tuple[dict, QualityAssessment]] = []
    semaphore = asyncio.Semaphore(concurrency)

    async def assess_with_semaphore(sample: dict) -> tuple[dict, QualityAssessment]:
        async with semaphore:
            assessment = await assess_sample(sample, all_questions, sample_ids, model)
            return (sample, assessment)

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=console,
    ) as progress:
        task = progress.add_task("Assessing samples...", total=len(samples))

        tasks = [assess_with_semaphore(s) for s in samples]

        for coro in asyncio.as_completed(tasks):
            result = await coro
            assessments.append(result)
            progress.update(task, advance=1)

    # Process assessments
    approved = []
    rejected = []
    duplicates = []

    seen_questions: set[str] = set()

    for sample, assessment in assessments:
        # Check for duplicates
        if assessment.is_duplicate_of:
            duplicates.append((sample, assessment))
            continue

        # Check quality threshold
        if assessment.quality_score < quality_threshold:
            rejected.append((sample, assessment))
            continue

        # Check for near-duplicate (same question text)
        q_normalized = sample["question"].lower().strip()
        if q_normalized in seen_questions:
            duplicates.append((sample, assessment))
            continue
        seen_questions.add(q_normalized)

        # Approve and update metadata (GoldSample format)
        sample["category"] = assessment.category
        sample["difficulty"] = assessment.difficulty
        sample["source_silver_id"] = sample["id"]  # Provenance
        sample["approved_at"] = datetime.now(UTC).isoformat()  # Required by GoldSample

        # Extra metadata (not in GoldSample but useful)
        sample["quality_score"] = assessment.quality_score
        sample["status"] = "approved"
        sample["reviewed_by"] = f"llm:{model}"
        sample["curation_reasoning"] = assessment.reasoning

        if assessment.issues:
            sample["curation_issues"] = assessment.issues

        approved.append((sample, assessment))

    # Save gold dataset
    gold_samples = [s for s, _ in approved]
    saved_count = save_gold_samples(gold_samples, gold_path)

    # Display results
    console.print("\n" + "=" * 60)

    # Summary table
    table = Table(title="Curation Results")
    table.add_column("Status", style="cyan")
    table.add_column("Count", style="green")
    table.add_column("Percentage", style="yellow")

    total = len(samples)
    pct = lambda n: f"{n / total * 100:.1f}%" if total > 0 else "0.0%"  # noqa: E731
    table.add_row("Total Input", str(total), "100%")
    table.add_row("Approved", str(len(approved)), pct(len(approved)))
    table.add_row("Rejected", str(len(rejected)), pct(len(rejected)))
    table.add_row("Duplicates", str(len(duplicates)), pct(len(duplicates)))

    console.print(table)

    # Category distribution
    if approved:
        cat_table = Table(title="Category Distribution (Approved)")
        cat_table.add_column("Category", style="cyan")
        cat_table.add_column("Count", style="green")

        categories: dict[str, int] = {}
        for _sample, assessment in approved:
            cat = assessment.category
            categories[cat] = categories.get(cat, 0) + 1

        for cat, count in sorted(categories.items(), key=lambda x: -x[1]):
            cat_table.add_row(cat, str(count))

        console.print(cat_table)

    # Difficulty distribution
    if approved:
        diff_table = Table(title="Difficulty Distribution (Approved)")
        diff_table.add_column("Difficulty", style="cyan")
        diff_table.add_column("Count", style="green")

        difficulties: dict[str, int] = {}
        for _sample, assessment in approved:
            diff = assessment.difficulty
            difficulties[diff] = difficulties.get(diff, 0) + 1

        for diff in ["simple", "medium", "complex"]:
            diff_table.add_row(diff, str(difficulties.get(diff, 0)))

        console.print(diff_table)

    # Show some rejected samples
    if rejected:
        console.print("\n[bold yellow]Sample Rejections:[/bold yellow]")
        for sample, assessment in rejected[:3]:
            console.print(f"  [{sample['id'][:8]}] Score: {assessment.quality_score:.2f}")
            console.print(f"    Q: {sample['question'][:60]}...")
            console.print(f"    Issues: {', '.join(assessment.issues) or 'Low quality'}")

    # Show duplicates
    if duplicates:
        console.print(f"\n[bold yellow]Removed {len(duplicates)} duplicates[/bold yellow]")

    console.print(f"\n[green]Saved {saved_count} samples to {gold_path}[/green]")

    return {
        "total": total,
        "approved": len(approved),
        "rejected": len(rejected),
        "duplicates": len(duplicates),
        "gold_path": str(gold_path),
    }


def parse_args() -> argparse.Namespace:
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(
        description="LLM-assisted dataset curation",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    parser.add_argument(
        "--silver",
        type=str,
        default="data/silver/generated.jsonl",
        help="Path to silver JSONL (default: data/silver/generated.jsonl)",
    )

    parser.add_argument(
        "--gold",
        type=str,
        default="data/gold/curated.jsonl",
        help="Path to gold JSONL (default: data/gold/curated.jsonl)",
    )

    parser.add_argument(
        "--threshold",
        type=float,
        default=0.6,
        help="Quality score threshold (default: 0.6)",
    )

    parser.add_argument(
        "--model",
        type=str,
        default=CURATION_MODEL,
        help=f"LLM model for curation (default: {CURATION_MODEL})",
    )

    parser.add_argument(
        "--concurrency",
        type=int,
        default=5,
        help="Max concurrent LLM calls (default: 5)",
    )

    return parser.parse_args()


async def main() -> int:
    """Main entry point."""
    args = parse_args()

    silver_path = Path(args.silver)
    gold_path = Path(args.gold)

    if not silver_path.exists():
        console.print(f"[red]Silver file not found: {silver_path}[/red]")
        return 1

    try:
        results = await curate_dataset(
            silver_path=silver_path,
            gold_path=gold_path,
            quality_threshold=args.threshold,
            model=args.model,
            concurrency=args.concurrency,
        )

        console.print("\n[bold green]Curation complete![/bold green]")
        console.print(f"Approved {results['approved']}/{results['total']} samples")

        return 0

    except Exception as e:
        console.print(f"[red]Curation failed: {e}[/red]")
        return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
