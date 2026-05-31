"""Dataset curation workflow for silver-to-gold samples."""

from datetime import UTC, datetime
from pathlib import Path

import structlog

from retrieval_agent.datasets.data_model import (
    GoldSample,
    SampleCategory,
    SilverSample,
)
from retrieval_agent.datasets.storage import (
    append_sample_jsonl,
    read_samples_jsonl,
    update_sample_in_jsonl,
)

logger = structlog.get_logger()


class DatasetCurator:
    """Curate silver samples to gold dataset.

    Provides methods for loading, reviewing, approving, and rejecting
    generated samples to create a high-quality gold dataset.
    """

    def __init__(
        self,
        silver_path: Path,
        gold_path: Path,
    ):
        """Initialize curator with file paths.

        Args:
            silver_path: Path to silver JSONL file.
            gold_path: Path to gold JSONL file (created if not exists).
        """
        self.silver_path = Path(silver_path)
        self.gold_path = Path(gold_path)

        # Ensure gold directory exists
        self.gold_path.parent.mkdir(parents=True, exist_ok=True)

    def load_pending_samples(self) -> list[SilverSample]:
        """Load samples with status='pending'.

        Returns:
            List of pending SilverSample objects.
        """
        if not self.silver_path.exists():
            logger.warning("silver_file_not_found", path=str(self.silver_path))
            return []

        all_samples = read_samples_jsonl(self.silver_path, SilverSample)
        pending = [s for s in all_samples if s.status == "pending"]

        logger.info(
            "pending_samples_loaded",
            total=len(all_samples),
            pending=len(pending),
        )

        return pending

    def get_stats(self) -> dict:
        """Get curation statistics.

        Returns:
            Dict with total, pending, approved, rejected counts
            and category distribution.
        """
        if not self.silver_path.exists():
            return {
                "total": 0,
                "pending": 0,
                "approved": 0,
                "rejected": 0,
                "category_distribution": {},
            }

        samples = read_samples_jsonl(self.silver_path, SilverSample)

        # Count by status
        pending = sum(1 for s in samples if s.status == "pending")
        approved = sum(1 for s in samples if s.status == "approved")
        rejected = sum(1 for s in samples if s.status == "rejected")

        # Category distribution for approved samples
        category_dist: dict[str, int] = {}
        for s in samples:
            if s.status == "approved" and s.category:
                category_dist[s.category] = category_dist.get(s.category, 0) + 1

        return {
            "total": len(samples),
            "pending": pending,
            "approved": approved,
            "rejected": rejected,
            "category_distribution": category_dist,
        }

    def approve_sample(
        self,
        sample_id: str,
        category: SampleCategory,
        reviewer: str | None = None,
    ) -> bool:
        """Approve a sample with category.

        Updates silver file and appends to gold file.

        Args:
            sample_id: ID of sample to approve.
            category: Category classification for this sample.
            reviewer: Optional reviewer identifier.

        Returns:
            True if successful.
        """
        # Load the sample
        samples = read_samples_jsonl(self.silver_path, SilverSample)
        sample = next((s for s in samples if s.id == sample_id), None)

        if sample is None:
            logger.warning("sample_not_found", sample_id=sample_id)
            return False

        if sample.status != "pending":
            logger.warning(
                "sample_already_reviewed",
                sample_id=sample_id,
                status=sample.status,
            )
            return False

        # Approve the sample
        sample.approve(category=category, reviewer=reviewer)

        # Check for duplicate in gold before appending
        gold_sample = sample.to_gold_sample()
        existing_gold = (
            read_samples_jsonl(self.gold_path, GoldSample) if self.gold_path.exists() else []
        )
        if any(g.id == gold_sample.id for g in existing_gold):
            logger.info("sample_already_in_gold", sample_id=sample_id)
        else:
            append_sample_jsonl(gold_sample, self.gold_path)

        # Then update silver file (non-idempotent rewrite)
        updated = update_sample_in_jsonl(
            self.silver_path,
            sample_id,
            {
                "status": "approved",
                "category": category,
                "reviewed_at": datetime.now(UTC),
                "reviewed_by": reviewer,
            },
            SilverSample,
        )

        if not updated:
            logger.error("failed_to_update_silver", sample_id=sample_id)
            return False

        logger.info(
            "sample_approved",
            sample_id=sample_id,
            category=category,
            reviewer=reviewer,
        )

        return True

    def reject_sample(
        self,
        sample_id: str,
        reason: str,
        reviewer: str | None = None,
    ) -> bool:
        """Reject a sample with reason.

        Updates silver file only.

        Args:
            sample_id: ID of sample to reject.
            reason: Explanation for rejection.
            reviewer: Optional reviewer identifier.

        Returns:
            True if successful.
        """
        # Update silver file
        updated = update_sample_in_jsonl(
            self.silver_path,
            sample_id,
            {
                "status": "rejected",
                "rejection_reason": reason,
                "reviewed_at": datetime.now(UTC),
                "reviewed_by": reviewer,
            },
            SilverSample,
        )

        if not updated:
            logger.warning("sample_not_found_for_rejection", sample_id=sample_id)
            return False

        logger.info(
            "sample_rejected",
            sample_id=sample_id,
            reason=reason,
            reviewer=reviewer,
        )

        return True

    def export_gold_dataset(self) -> list[GoldSample]:
        """Export all approved samples as GoldSample objects.

        Returns:
            List of GoldSample objects from the gold file.
        """
        if not self.gold_path.exists():
            logger.warning("gold_file_not_found", path=str(self.gold_path))
            return []

        samples = read_samples_jsonl(self.gold_path, GoldSample)

        logger.info(
            "gold_dataset_exported",
            count=len(samples),
        )

        return samples

    def get_sample_by_id(self, sample_id: str) -> SilverSample | None:
        """Get a specific sample by ID.

        Args:
            sample_id: ID of sample to retrieve.

        Returns:
            SilverSample or None if not found.
        """
        if not self.silver_path.exists():
            return None

        samples = read_samples_jsonl(self.silver_path, SilverSample)
        return next((s for s in samples if s.id == sample_id), None)
