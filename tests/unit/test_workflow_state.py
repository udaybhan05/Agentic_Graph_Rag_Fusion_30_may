"""Unit tests for workflow state management."""

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

ragas = pytest.importorskip("ragas", reason="requires 'evaluation' extras (ragas)")

from retrieval_agent.evaluation.workflow_state import (  # noqa: E402
    WorkflowManifest,
    WorkflowStateManager,
)


class TestWorkflowManifest:
    """Tests for WorkflowManifest data model."""

    def test_empty_manifest_has_defaults(self) -> None:
        """Test that empty manifest has sensible defaults."""
        manifest = WorkflowManifest.empty()

        assert manifest.documents_hash == ""
        assert manifest.silver_hash == ""
        assert manifest.gold_hash == ""
        assert manifest.phoenix_dataset_name is None
        assert manifest.version == "1.0"

    def test_manifest_serialization_roundtrip(self, tmp_path: Path) -> None:
        """Test manifest can be serialized and deserialized."""
        manifest = WorkflowManifest(
            documents_hash="abc123",
            silver_hash="def456",
            silver_source_docs_hash="abc123",
            gold_hash="ghi789",
            gold_source_silver_hash="def456",
            phoenix_dataset_name="test-dataset",
            phoenix_source_gold_hash="ghi789",
            document_count=10,
            silver_sample_count=100,
            gold_sample_count=90,
        )

        # Serialize
        json_str = manifest.model_dump_json()

        # Deserialize
        loaded = WorkflowManifest.model_validate_json(json_str)

        assert loaded.documents_hash == "abc123"
        assert loaded.silver_hash == "def456"
        assert loaded.gold_hash == "ghi789"
        assert loaded.phoenix_dataset_name == "test-dataset"
        assert loaded.document_count == 10
        assert loaded.silver_sample_count == 100
        assert loaded.gold_sample_count == 90


class TestWorkflowStateManagerHashing:
    """Tests for hashing functions."""

    def test_compute_documents_hash_deterministic(self) -> None:
        """Test that document hash is deterministic."""
        manager = WorkflowStateManager()

        # Create mock documents
        doc1 = MagicMock()
        doc1.filename = "file1.pdf"
        doc1.size_bytes = 1000

        doc2 = MagicMock()
        doc2.filename = "file2.pdf"
        doc2.size_bytes = 2000

        # Same docs in different order should give same hash
        hash1 = manager.compute_documents_hash([doc1, doc2])
        hash2 = manager.compute_documents_hash([doc2, doc1])

        assert hash1 == hash2
        assert len(hash1) == 16  # 16 hex chars

    def test_compute_documents_hash_changes_with_content(self) -> None:
        """Test that document hash changes when content changes."""
        manager = WorkflowStateManager()

        doc1 = MagicMock()
        doc1.filename = "file1.pdf"
        doc1.size_bytes = 1000

        doc2 = MagicMock()
        doc2.filename = "file1.pdf"
        doc2.size_bytes = 2000  # Different size

        hash1 = manager.compute_documents_hash([doc1])
        hash2 = manager.compute_documents_hash([doc2])

        assert hash1 != hash2

    def test_compute_file_hash_nonexistent(self) -> None:
        """Test file hash returns empty string for missing file."""
        manager = WorkflowStateManager()

        result = manager.compute_file_hash(Path("/nonexistent/file.txt"))

        assert result == ""

    def test_compute_file_hash_deterministic(self, tmp_path: Path) -> None:
        """Test file hash is deterministic."""
        manager = WorkflowStateManager()

        test_file = tmp_path / "test.txt"
        test_file.write_text("Hello, World!")

        hash1 = manager.compute_file_hash(test_file)
        hash2 = manager.compute_file_hash(test_file)

        assert hash1 == hash2
        assert len(hash1) == 16

    def test_compute_file_hash_changes_with_content(self, tmp_path: Path) -> None:
        """Test file hash changes when content changes."""
        manager = WorkflowStateManager()

        test_file = tmp_path / "test.txt"

        test_file.write_text("Content A")
        hash1 = manager.compute_file_hash(test_file)

        test_file.write_text("Content B")
        hash2 = manager.compute_file_hash(test_file)

        assert hash1 != hash2


class TestWorkflowStateManagerManifest:
    """Tests for manifest load/save."""

    def test_load_manifest_returns_none_if_missing(self, tmp_path: Path) -> None:
        """Test loading missing manifest returns None."""
        manager = WorkflowStateManager()
        manager.MANIFEST_PATH = tmp_path / "nonexistent.json"

        result = manager.load_manifest()

        assert result is None

    def test_save_and_load_manifest(self, tmp_path: Path) -> None:
        """Test manifest roundtrip via file."""
        manager = WorkflowStateManager()
        manager.MANIFEST_PATH = tmp_path / "manifest.json"

        original = WorkflowManifest(
            documents_hash="abc123",
            document_count=5,
        )

        manager.save_manifest(original)
        loaded = manager.load_manifest()

        assert loaded is not None
        assert loaded.documents_hash == "abc123"
        assert loaded.document_count == 5

    def test_load_manifest_handles_invalid_json(self, tmp_path: Path) -> None:
        """Test loading invalid JSON returns None."""
        manager = WorkflowStateManager()
        manager.MANIFEST_PATH = tmp_path / "manifest.json"
        manager.MANIFEST_PATH.write_text("not valid json")

        result = manager.load_manifest()

        assert result is None


class TestWorkflowStateManagerDocuments:
    """Tests for document sync checking."""

    @pytest.mark.asyncio
    async def test_check_documents_sync_all_in_sync(self, tmp_path: Path) -> None:
        """Test documents sync check when all files match."""
        manager = WorkflowStateManager()
        manager.DOCUMENTS_PATH = tmp_path / "documents"
        manager.DOCUMENTS_PATH.mkdir()

        # Create mock documents
        doc1 = MagicMock()
        doc1.filename = "file1.pdf"
        doc1.size_bytes = 100
        doc1.needs_download.return_value = False

        # Create local file
        (manager.DOCUMENTS_PATH / "file1.pdf").write_bytes(b"x" * 100)

        # Manifest with matching hash
        manifest = WorkflowManifest.empty()
        manifest.documents_hash = manager.compute_documents_hash([doc1])

        in_sync, to_download, reason = await manager.check_documents_sync([doc1], manifest)

        assert in_sync is True
        assert to_download == []
        assert "in sync" in reason

    @pytest.mark.asyncio
    async def test_check_documents_sync_new_files(self, tmp_path: Path) -> None:
        """Test documents sync check when GCS has new files."""
        manager = WorkflowStateManager()
        manager.DOCUMENTS_PATH = tmp_path / "documents"
        manager.DOCUMENTS_PATH.mkdir()

        # Create mock document that needs download
        doc1 = MagicMock()
        doc1.filename = "new_file.pdf"
        doc1.size_bytes = 100
        doc1.needs_download.return_value = True

        # Empty manifest
        manifest = WorkflowManifest.empty()

        in_sync, to_download, reason = await manager.check_documents_sync([doc1], manifest)

        assert in_sync is False
        assert len(to_download) == 1
        assert to_download[0].filename == "new_file.pdf"

    @pytest.mark.asyncio
    async def test_check_documents_sync_missing_local(self, tmp_path: Path) -> None:
        """Test documents sync check when local file is missing."""
        manager = WorkflowStateManager()
        manager.DOCUMENTS_PATH = tmp_path / "documents"
        manager.DOCUMENTS_PATH.mkdir()

        doc1 = MagicMock()
        doc1.filename = "missing.pdf"
        doc1.size_bytes = 100
        doc1.needs_download.return_value = True

        # Manifest claims it was synced
        manifest = WorkflowManifest(documents_hash=manager.compute_documents_hash([doc1]))

        in_sync, to_download, reason = await manager.check_documents_sync([doc1], manifest)

        assert in_sync is False
        assert "missing" in reason


class TestWorkflowStateManagerSilver:
    """Tests for silver dataset validation."""

    def test_check_silver_valid_file_missing(self, tmp_path: Path) -> None:
        """Test silver check when file doesn't exist."""
        manager = WorkflowStateManager()
        manager.SILVER_PATH = tmp_path / "nonexistent.jsonl"

        manifest = WorkflowManifest.empty()

        valid, reason = manager.check_silver_valid(manifest)

        assert valid is False
        assert "does not exist" in reason

    def test_check_silver_valid_docs_changed(self, tmp_path: Path) -> None:
        """Test silver check when source documents changed."""
        manager = WorkflowStateManager()
        manager.SILVER_PATH = tmp_path / "silver.jsonl"
        manager.SILVER_PATH.write_text('{"id": "1"}\n')

        manifest = WorkflowManifest(
            documents_hash="new_hash",
            silver_source_docs_hash="old_hash",  # Different!
            silver_hash=manager.compute_file_hash(manager.SILVER_PATH),
        )

        valid, reason = manager.check_silver_valid(manifest)

        assert valid is False
        assert "documents changed" in reason

    def test_check_silver_valid_all_good(self, tmp_path: Path) -> None:
        """Test silver check when everything matches."""
        manager = WorkflowStateManager()
        manager.SILVER_PATH = tmp_path / "silver.jsonl"
        manager.SILVER_PATH.write_text('{"id": "1"}\n{"id": "2"}\n')

        silver_hash = manager.compute_file_hash(manager.SILVER_PATH)
        manifest = WorkflowManifest(
            documents_hash="docs_hash",
            silver_source_docs_hash="docs_hash",  # Matches!
            silver_hash=silver_hash,
            silver_sample_count=2,
            silver_generated_at=datetime.now(UTC),
        )

        valid, reason = manager.check_silver_valid(manifest)

        assert valid is True
        assert "2 samples" in reason


class TestWorkflowStateManagerGold:
    """Tests for gold dataset validation."""

    def test_check_gold_valid_file_missing(self, tmp_path: Path) -> None:
        """Test gold check when file doesn't exist."""
        manager = WorkflowStateManager()
        manager.GOLD_PATH = tmp_path / "nonexistent.jsonl"

        manifest = WorkflowManifest.empty()

        valid, reason = manager.check_gold_valid(manifest)

        assert valid is False
        assert "does not exist" in reason

    def test_check_gold_valid_silver_changed(self, tmp_path: Path) -> None:
        """Test gold check when source silver changed."""
        manager = WorkflowStateManager()
        manager.GOLD_PATH = tmp_path / "gold.jsonl"
        manager.GOLD_PATH.write_text('{"id": "1"}\n')

        manifest = WorkflowManifest(
            silver_hash="new_hash",
            gold_source_silver_hash="old_hash",  # Different!
            gold_hash=manager.compute_file_hash(manager.GOLD_PATH),
        )

        valid, reason = manager.check_gold_valid(manifest)

        assert valid is False
        assert "silver changed" in reason

    def test_check_gold_valid_all_good(self, tmp_path: Path) -> None:
        """Test gold check when everything matches."""
        manager = WorkflowStateManager()
        manager.GOLD_PATH = tmp_path / "gold.jsonl"
        manager.GOLD_PATH.write_text('{"id": "1"}\n')

        gold_hash = manager.compute_file_hash(manager.GOLD_PATH)
        manifest = WorkflowManifest(
            silver_hash="silver_hash",
            gold_source_silver_hash="silver_hash",  # Matches!
            gold_hash=gold_hash,
            gold_sample_count=1,
            gold_curated_at=datetime.now(UTC),
        )

        valid, reason = manager.check_gold_valid(manifest)

        assert valid is True
        assert "1 samples" in reason


class TestWorkflowStateManagerPhoenix:
    """Tests for Phoenix sync checking."""

    @pytest.mark.asyncio
    async def test_check_phoenix_sync_dataset_missing(self) -> None:
        """Test Phoenix check when dataset doesn't exist."""
        manager = WorkflowStateManager()

        mock_uploader = AsyncMock()
        mock_uploader.check_exists.return_value = False

        manifest = WorkflowManifest.empty()

        in_sync, reason = await manager.check_phoenix_sync(mock_uploader, "test-dataset", manifest)

        assert in_sync is False
        assert "not found" in reason

    @pytest.mark.asyncio
    async def test_check_phoenix_sync_gold_changed(self) -> None:
        """Test Phoenix check when gold file changed since upload."""
        manager = WorkflowStateManager()

        mock_uploader = AsyncMock()
        mock_uploader.check_exists.return_value = True

        manifest = WorkflowManifest(
            gold_hash="new_hash",
            phoenix_source_gold_hash="old_hash",  # Different!
            phoenix_dataset_name="test-dataset",
        )

        in_sync, reason = await manager.check_phoenix_sync(mock_uploader, "test-dataset", manifest)

        assert in_sync is False
        assert "changed" in reason

    @pytest.mark.asyncio
    async def test_check_phoenix_sync_all_good(self) -> None:
        """Test Phoenix check when everything matches."""
        manager = WorkflowStateManager()

        mock_uploader = AsyncMock()
        mock_uploader.check_exists.return_value = True

        manifest = WorkflowManifest(
            gold_hash="gold_hash",
            phoenix_source_gold_hash="gold_hash",  # Matches!
            phoenix_dataset_name="test-dataset",
            phoenix_uploaded_at=datetime.now(UTC),
        )

        in_sync, reason = await manager.check_phoenix_sync(mock_uploader, "test-dataset", manifest)

        assert in_sync is True
        assert "Uploaded" in reason


class TestWorkflowStateManagerUpdates:
    """Tests for manifest update methods."""

    def test_update_documents_state(self) -> None:
        """Test updating document state in manifest."""
        manager = WorkflowStateManager()

        doc1 = MagicMock()
        doc1.filename = "file1.pdf"
        doc1.size_bytes = 1000

        manifest = WorkflowManifest.empty()
        manager.update_documents_state(manifest, [doc1])

        assert manifest.documents_hash != ""
        assert manifest.document_count == 1
        assert manifest.documents_synced_at is not None

    def test_update_silver_state(self, tmp_path: Path) -> None:
        """Test updating silver state in manifest."""
        manager = WorkflowStateManager()
        manager.SILVER_PATH = tmp_path / "silver.jsonl"
        manager.SILVER_PATH.write_text('{"id": "1"}\n{"id": "2"}\n')

        manifest = WorkflowManifest(documents_hash="docs_hash")
        manager.update_silver_state(manifest)

        assert manifest.silver_hash != ""
        assert manifest.silver_sample_count == 2
        assert manifest.silver_generated_at is not None
        assert manifest.silver_source_docs_hash == "docs_hash"

    def test_update_gold_state(self, tmp_path: Path) -> None:
        """Test updating gold state in manifest."""
        manager = WorkflowStateManager()
        manager.GOLD_PATH = tmp_path / "gold.jsonl"
        manager.GOLD_PATH.write_text('{"id": "1"}\n')

        manifest = WorkflowManifest(silver_hash="silver_hash")
        manager.update_gold_state(manifest)

        assert manifest.gold_hash != ""
        assert manifest.gold_sample_count == 1
        assert manifest.gold_curated_at is not None
        assert manifest.gold_source_silver_hash == "silver_hash"

    def test_update_phoenix_state(self) -> None:
        """Test updating Phoenix state in manifest."""
        manager = WorkflowStateManager()

        manifest = WorkflowManifest(gold_hash="gold_hash")
        manager.update_phoenix_state(manifest, "test-dataset")

        assert manifest.phoenix_dataset_name == "test-dataset"
        assert manifest.phoenix_uploaded_at is not None
        assert manifest.phoenix_source_gold_hash == "gold_hash"


class TestCountJsonlSamples:
    """Tests for JSONL sample counting."""

    def test_count_jsonl_samples_nonexistent(self, tmp_path: Path) -> None:
        """Test counting samples in nonexistent file."""
        manager = WorkflowStateManager()

        result = manager.count_jsonl_samples(tmp_path / "missing.jsonl")

        assert result == 0

    def test_count_jsonl_samples_empty(self, tmp_path: Path) -> None:
        """Test counting samples in empty file."""
        manager = WorkflowStateManager()
        test_file = tmp_path / "empty.jsonl"
        test_file.write_text("")

        result = manager.count_jsonl_samples(test_file)

        assert result == 0

    def test_count_jsonl_samples_with_content(self, tmp_path: Path) -> None:
        """Test counting samples in file with content."""
        manager = WorkflowStateManager()
        test_file = tmp_path / "samples.jsonl"
        test_file.write_text('{"id": "1"}\n{"id": "2"}\n{"id": "3"}\n')

        result = manager.count_jsonl_samples(test_file)

        assert result == 3

    def test_count_jsonl_samples_skips_blank_lines(self, tmp_path: Path) -> None:
        """Test that blank lines are not counted."""
        manager = WorkflowStateManager()
        test_file = tmp_path / "samples.jsonl"
        test_file.write_text('{"id": "1"}\n\n{"id": "2"}\n  \n')

        result = manager.count_jsonl_samples(test_file)

        assert result == 2
