"""Data models for the golden dataset pipeline.

This module defines Pydantic models for synthetic sample generation,
curation workflow, and Phoenix dataset upload.
"""

import os
import uuid
from collections import Counter
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

# Type aliases
SampleStatus = Literal["pending", "approved", "rejected"]
SampleCategory = Literal[
    "factual", "reasoning", "comparison", "procedural", "clarification", "multi-hop"
]
DifficultyLevel = Literal["simple", "medium", "complex"]


class SilverSample(BaseModel):
    """A generated Q&A pair awaiting curation.

    Silver samples are produced by the RAGAS TestsetGenerator and
    require human review before being promoted to the gold dataset.
    """

    # Identity
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))

    # Content (from generator)
    question: str = Field(..., min_length=1)
    expected_answer: str = Field(...)
    context_references: list[str] = Field(
        default_factory=list, description="Source document references"
    )

    # Classification
    category: SampleCategory | None = Field(None, description="Question type category")
    difficulty: DifficultyLevel = Field(default="medium")
    synthesizer_name: str | None = Field(None, description="RAGAS synthesizer that generated this")

    # Curation status
    status: SampleStatus = Field(default="pending")
    rejection_reason: str | None = Field(None, description="Why sample was rejected")

    # Timestamps
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    reviewed_at: datetime | None = Field(None)
    reviewed_by: str | None = Field(None, description="Reviewer identifier")

    def approve(self, category: SampleCategory, reviewer: str | None = None) -> None:
        """Mark sample as approved with category.

        Args:
            category: The category classification for this sample.
            reviewer: Optional reviewer identifier for audit trail.
        """
        self.status = "approved"
        self.category = category
        self.reviewed_at = datetime.now(UTC)
        self.reviewed_by = reviewer

    def reject(self, reason: str, reviewer: str | None = None) -> None:
        """Mark sample as rejected with reason.

        Args:
            reason: Explanation for why the sample was rejected.
            reviewer: Optional reviewer identifier for audit trail.
        """
        self.status = "rejected"
        self.rejection_reason = reason
        self.reviewed_at = datetime.now(UTC)
        self.reviewed_by = reviewer

    def to_gold_sample(self) -> "GoldSample":
        """Convert approved sample to gold sample.

        Returns:
            GoldSample instance with approved content.

        Raises:
            ValueError: If sample is not approved or category is not set.
        """
        if self.status != "approved":
            raise ValueError("Only approved samples can be converted to gold")
        if self.category is None:
            raise ValueError("Category must be set before conversion")

        return GoldSample(
            id=self.id,
            question=self.question,
            expected_answer=self.expected_answer,
            context_references=self.context_references,
            category=self.category,
            difficulty=self.difficulty,
            source_silver_id=self.id,
            approved_at=self.reviewed_at or datetime.now(UTC),
        )


class GoldSample(BaseModel):
    """A curated, approved sample in the gold dataset.

    Gold samples have been reviewed and approved for use in
    systematic RAG evaluation and testing.
    """

    # Identity
    id: str = Field(...)

    # Content
    question: str = Field(...)
    expected_answer: str = Field(...)
    context_references: list[str] = Field(default_factory=list)

    # Classification (required for gold)
    category: SampleCategory = Field(...)
    difficulty: DifficultyLevel = Field(default="medium")

    # Provenance
    source_silver_id: str | None = Field(None, description="Original silver sample ID")
    approved_at: datetime = Field(...)

    def to_phoenix_dataset_row(self) -> tuple[dict, dict]:
        """Convert to Phoenix dataset format (inputs, outputs).

        Returns:
            Tuple of (inputs dict, outputs dict) for Phoenix API.
        """
        inputs = {
            "question": self.question,
            "context_references": self.context_references,
        }
        outputs = {
            "expected_answer": self.expected_answer,
            "category": self.category,
            "difficulty": self.difficulty,
        }
        return inputs, outputs


class GoldenDataset(BaseModel):
    """A curated collection of gold samples with metadata.

    Represents a complete dataset ready for upload to Phoenix
    or use in experiment tracking.
    """

    # Identity
    name: str = Field(..., description="Dataset name for Phoenix")
    version: str = Field(default="1.0")

    # Content
    samples: list[GoldSample] = Field(default_factory=list)

    # Metadata
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    description: str | None = Field(None)

    @property
    def total_samples(self) -> int:
        """Total number of samples in the dataset."""
        return len(self.samples)

    @property
    def category_distribution(self) -> dict[str, int]:
        """Count of samples by category."""
        counter = Counter(s.category for s in self.samples)
        return {str(k): v for k, v in counter.items()}

    @property
    def difficulty_distribution(self) -> dict[str, int]:
        """Count of samples by difficulty level."""
        counter = Counter(s.difficulty for s in self.samples)
        return {str(k): v for k, v in counter.items()}

    def validate_completeness(self) -> list[str]:
        """Check if dataset meets success criteria.

        Returns:
            List of validation issues (empty if valid).
        """
        issues = []

        # SC-003: At least 150 samples
        if self.total_samples < 150:
            issues.append(f"Need 150+ samples, have {self.total_samples}")

        # SC-004: At least 6 categories with 10+ samples each
        cat_dist = self.category_distribution
        if len(cat_dist) < 6:
            issues.append(f"Need 6 categories, have {len(cat_dist)}")

        for cat, count in cat_dist.items():
            if count < 10:
                issues.append(f"Category '{cat}' has {count} samples (need 10+)")

        return issues

    def to_phoenix_format(self) -> tuple[list[dict], list[dict]]:
        """Convert to Phoenix datasets API format.

        Returns:
            Tuple of (inputs list, outputs list) for Phoenix API.
        """
        inputs = []
        outputs = []
        for sample in self.samples:
            inp, out = sample.to_phoenix_dataset_row()
            inputs.append(inp)
            outputs.append(out)
        return inputs, outputs


class DatasetGenerationConfig(BaseModel):
    """Configuration for synthetic dataset generation.

    Specifies source documents, target count, and output location.
    """

    # Target
    target_samples: int = Field(default=200, ge=10)

    # Sources
    documents_path: str = Field(..., description="Path to knowledge base documents")

    # Generation (reads from LLM_MODEL env var, falls back to vertex_ai/gemini-2.5-flash)
    model: str = Field(
        default_factory=lambda: os.environ.get("LLM_MODEL", "vertex_ai/gemini-2.5-flash")
    )

    # Output
    output_path: str = Field(default="data/silver/generated.jsonl")
