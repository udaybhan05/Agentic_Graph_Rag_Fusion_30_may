"""Workflow state management for smart evaluation caching.

Tracks the state of evaluation artifacts to enable intelligent
skip logic in the eval_full workflow.
"""

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import structlog
from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from retrieval_agent.datasets.phoenix_uploader import PhoenixUploader
    from retrieval_agent.gcs.operations import SourceDocument

logger = structlog.get_logger(__name__)


class WorkflowManifest(BaseModel):
    """Tracks the state of evaluation artifacts for smart caching.

    The manifest uses content hashes to track dependencies between artifacts:
    - documents_hash: Hash of (filename, size_bytes) tuples from GCS
    - silver_hash: SHA256 of silver.jsonl file
    - gold_hash: SHA256 of gold.jsonl file

    Each artifact also tracks which source it was derived from:
    - silver_source_docs_hash: documents_hash when silver was generated
    - gold_source_silver_hash: silver_hash when gold was curated
    - phoenix_source_gold_hash: gold_hash when uploaded to Phoenix

    This enables cascading invalidation: if documents change, silver becomes
    invalid, which invalidates gold, which invalidates the Phoenix dataset.
    """

    # Document state
    documents_hash: str = Field(default="", description="Hash of (filename, size) tuples")
    documents_synced_at: datetime | None = Field(default=None)
    document_count: int = Field(default=0)

    # Silver dataset state
    silver_hash: str = Field(default="", description="SHA256 of silver.jsonl")
    silver_generated_at: datetime | None = Field(default=None)
    silver_sample_count: int = Field(default=0)
    silver_source_docs_hash: str = Field(default="", description="docs hash when generated")

    # Gold dataset state
    gold_hash: str = Field(default="", description="SHA256 of gold.jsonl")
    gold_curated_at: datetime | None = Field(default=None)
    gold_sample_count: int = Field(default=0)
    gold_source_silver_hash: str = Field(default="", description="silver hash when curated")

    # Phoenix state
    phoenix_dataset_name: str | None = Field(default=None)
    phoenix_uploaded_at: datetime | None = Field(default=None)
    phoenix_source_gold_hash: str = Field(default="", description="gold hash when uploaded")

    # Metadata
    last_updated: datetime = Field(default_factory=lambda: datetime.now(UTC))
    version: str = Field(default="1.0")

    model_config = {"frozen": False}

    @classmethod
    def empty(cls) -> "WorkflowManifest":
        """Create empty manifest for first run."""
        return cls()


class WorkflowStateManager:
    """Manages workflow state and smart caching decisions.

    This class provides methods to:
    - Compute content hashes for documents and files
    - Load/save the manifest file
    - Check if each workflow step can be skipped

    Example:
        >>> manager = WorkflowStateManager()
        >>> manifest = manager.load_manifest() or WorkflowManifest.empty()
        >>> in_sync, to_download, reason = await manager.check_documents_sync(gcs_docs, manifest)
        >>> if in_sync:
        ...     print("Skipping download")
    """

    _PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent

    MANIFEST_PATH = _PROJECT_ROOT / "data/.eval_manifest.json"
    DOCUMENTS_PATH = _PROJECT_ROOT / "data/documents"
    SILVER_PATH = _PROJECT_ROOT / "data/silver/generated.jsonl"
    GOLD_PATH = _PROJECT_ROOT / "data/gold/curated.jsonl"

    def compute_documents_hash(self, docs: list["SourceDocument"]) -> str:
        """Compute hash of document metadata for comparison.

        Uses (filename, size_bytes) tuples sorted alphabetically.
        This detects added, removed, or changed files.

        Args:
            docs: List of SourceDocument objects from GCS.

        Returns:
            16-character hex hash string.
        """
        sorted_docs = sorted((d.filename, d.size_bytes) for d in docs)
        content = json.dumps(sorted_docs, sort_keys=True)
        return hashlib.sha256(content.encode()).hexdigest()[:16]

    def compute_file_hash(self, path: Path) -> str:
        """Compute SHA256 hash of file contents.

        Args:
            path: Path to the file.

        Returns:
            16-character hex hash string, or empty string if file doesn't exist.
        """
        if not path.exists():
            return ""
        hasher = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(8192), b""):
                hasher.update(chunk)
        return hasher.hexdigest()[:16]

    def count_jsonl_samples(self, path: Path) -> int:
        """Count number of samples in a JSONL file.

        Args:
            path: Path to the JSONL file.

        Returns:
            Number of non-empty lines in the file.
        """
        if not path.exists():
            return 0
        with path.open() as f:
            return sum(1 for line in f if line.strip())

    def load_manifest(self) -> WorkflowManifest | None:
        """Load existing manifest from disk.

        Returns:
            WorkflowManifest if file exists and is valid, None otherwise.
        """
        if not self.MANIFEST_PATH.exists():
            logger.debug("manifest_not_found", path=str(self.MANIFEST_PATH))
            return None
        try:
            data = json.loads(self.MANIFEST_PATH.read_text())
            manifest = WorkflowManifest.model_validate(data)
            logger.debug("manifest_loaded", last_updated=str(manifest.last_updated))
            return manifest
        except Exception as e:
            logger.warning("manifest_load_failed", error=str(e))
            return None

    def save_manifest(self, manifest: WorkflowManifest) -> None:
        """Save manifest to disk.

        Args:
            manifest: The manifest to save.
        """
        manifest.last_updated = datetime.now(UTC)
        self.MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
        self.MANIFEST_PATH.write_text(manifest.model_dump_json(indent=2))
        logger.debug("manifest_saved", path=str(self.MANIFEST_PATH))

    async def check_documents_sync(
        self,
        gcs_docs: list["SourceDocument"],
        manifest: WorkflowManifest,
    ) -> tuple[bool, list["SourceDocument"], str]:
        """Check if local documents are in sync with GCS.

        Compares document hashes and checks local file existence.

        Args:
            gcs_docs: List of documents from GCS.
            manifest: Current workflow manifest.

        Returns:
            Tuple of (all_in_sync, docs_to_download, reason).
        """
        current_hash = self.compute_documents_hash(gcs_docs)

        # Check if GCS content changed
        if current_hash != manifest.documents_hash:
            # Find which docs need download
            to_download = []
            for doc in gcs_docs:
                local_path = self.DOCUMENTS_PATH / doc.filename
                if doc.needs_download(local_path):
                    to_download.append(doc)

            if to_download:
                return (
                    False,
                    to_download,
                    f"GCS changed, {len(to_download)}/{len(gcs_docs)} files need download",
                )
            else:
                # Hash changed but all files exist - possibly new manifest
                return True, [], "GCS changed but all local files match"

        # Verify all local files still exist
        missing = []
        for doc in gcs_docs:
            local_path = self.DOCUMENTS_PATH / doc.filename
            if not local_path.exists():
                missing.append(doc)

        if missing:
            return False, missing, f"{len(missing)} local files missing"

        return True, [], f"All {len(gcs_docs)} documents in sync"

    def check_silver_valid(self, manifest: WorkflowManifest) -> tuple[bool, str]:
        """Check if silver dataset is valid for current documents.

        Args:
            manifest: Current workflow manifest.

        Returns:
            Tuple of (is_valid, reason).
        """
        # Check file exists
        if not self.SILVER_PATH.exists():
            return False, "Silver file does not exist"

        # Check source docs haven't changed
        if manifest.silver_source_docs_hash != manifest.documents_hash:
            return False, "Source documents changed since generation"

        # Check file content hasn't been modified externally
        current_hash = self.compute_file_hash(self.SILVER_PATH)
        if current_hash != manifest.silver_hash:
            return False, "Silver file was modified externally"

        return True, f"{manifest.silver_sample_count} samples from {manifest.silver_generated_at}"

    def check_gold_valid(self, manifest: WorkflowManifest) -> tuple[bool, str]:
        """Check if gold dataset is valid for current silver.

        Args:
            manifest: Current workflow manifest.

        Returns:
            Tuple of (is_valid, reason).
        """
        # Check file exists
        if not self.GOLD_PATH.exists():
            return False, "Gold file does not exist"

        # Check source silver hasn't changed
        if manifest.gold_source_silver_hash != manifest.silver_hash:
            return False, "Source silver changed since curation"

        # Check file content hasn't been modified externally
        current_hash = self.compute_file_hash(self.GOLD_PATH)
        if current_hash != manifest.gold_hash:
            return False, "Gold file was modified externally"

        return True, f"{manifest.gold_sample_count} samples from {manifest.gold_curated_at}"

    async def check_phoenix_sync(
        self,
        uploader: "PhoenixUploader",
        dataset_name: str,
        manifest: WorkflowManifest,
    ) -> tuple[bool, str]:
        """Check if Phoenix dataset is in sync with local gold.

        Args:
            uploader: PhoenixUploader instance.
            dataset_name: Name of the dataset to check.
            manifest: Current workflow manifest.

        Returns:
            Tuple of (is_in_sync, reason).
        """
        # Check if dataset exists in Phoenix
        exists = await uploader.check_exists(dataset_name)
        if not exists:
            return False, f"Dataset '{dataset_name}' not found in Phoenix"

        # Check if source gold hasn't changed
        if manifest.phoenix_source_gold_hash != manifest.gold_hash:
            return False, "Gold file changed since upload"

        # Check dataset name matches
        if manifest.phoenix_dataset_name != dataset_name:
            return False, f"Different dataset name (was {manifest.phoenix_dataset_name})"

        return True, f"Uploaded at {manifest.phoenix_uploaded_at}"

    def update_documents_state(
        self,
        manifest: WorkflowManifest,
        gcs_docs: list["SourceDocument"],
    ) -> None:
        """Update manifest after document sync.

        Args:
            manifest: Manifest to update.
            gcs_docs: List of documents from GCS.
        """
        manifest.documents_hash = self.compute_documents_hash(gcs_docs)
        manifest.documents_synced_at = datetime.now(UTC)
        manifest.document_count = len(gcs_docs)

    def update_silver_state(self, manifest: WorkflowManifest) -> None:
        """Update manifest after silver generation.

        Args:
            manifest: Manifest to update.
        """
        manifest.silver_hash = self.compute_file_hash(self.SILVER_PATH)
        manifest.silver_generated_at = datetime.now(UTC)
        manifest.silver_sample_count = self.count_jsonl_samples(self.SILVER_PATH)
        manifest.silver_source_docs_hash = manifest.documents_hash

    def update_gold_state(self, manifest: WorkflowManifest) -> None:
        """Update manifest after gold curation.

        Args:
            manifest: Manifest to update.
        """
        manifest.gold_hash = self.compute_file_hash(self.GOLD_PATH)
        manifest.gold_curated_at = datetime.now(UTC)
        manifest.gold_sample_count = self.count_jsonl_samples(self.GOLD_PATH)
        manifest.gold_source_silver_hash = manifest.silver_hash

    def update_phoenix_state(
        self,
        manifest: WorkflowManifest,
        dataset_name: str,
    ) -> None:
        """Update manifest after Phoenix upload.

        Args:
            manifest: Manifest to update.
            dataset_name: Name of the uploaded dataset.
        """
        manifest.phoenix_dataset_name = dataset_name
        manifest.phoenix_uploaded_at = datetime.now(UTC)
        manifest.phoenix_source_gold_hash = manifest.gold_hash
