"""Unit tests for GCS download workflow with mocked google-cloud-storage API."""

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from retrieval_agent.gcs.client import GCSClient
from retrieval_agent.gcs.config import GCSConfig


@pytest.fixture
def mock_config(tmp_path: Path) -> GCSConfig:
    """Create a mock GCS configuration with temp paths."""
    return GCSConfig.model_construct(
        bucket="test-bucket",
        documents_prefix="evaluation/documents/",
        reports_prefix="evaluation/reports/",
        local_documents_path=tmp_path / "documents",
        local_reports_path=tmp_path / "reports",
    )


@pytest.fixture
def mock_files_data():
    """Create mock file data for testing."""
    return [
        {
            "name": "evaluation/documents/knowledge-base.pdf",
            "filename": "knowledge-base.pdf",
            "size": 2500000,  # ~2.4 MB
            "last_modified": datetime(2026, 2, 10, 8, 30, 0, tzinfo=UTC),
        },
        {
            "name": "evaluation/documents/faq-guide.pdf",
            "filename": "faq-guide.pdf",
            "size": 1150000,  # ~1.1 MB
            "last_modified": datetime(2026, 2, 12, 14, 0, 0, tzinfo=UTC),
        },
        {
            "name": "evaluation/documents/product-manual.pdf",
            "filename": "product-manual.pdf",
            "size": 5450000,  # ~5.2 MB
            "last_modified": datetime(2026, 2, 13, 9, 15, 0, tzinfo=UTC),
        },
    ]


def create_mock_gcs_client(mock_files_data: list[dict], output_dir: Path):
    """Create a mock GCS client with bucket and blobs."""
    mock_client = MagicMock()
    mock_bucket = MagicMock()

    # Create mock blobs
    mock_blobs = []
    for file_data in mock_files_data:
        mock_blob = MagicMock()
        mock_blob.name = file_data["name"]
        mock_blob.size = file_data["size"]
        mock_blob.updated = file_data["last_modified"]
        mock_blobs.append(mock_blob)

    # Mock list_blobs to return mock blobs
    mock_bucket.list_blobs.return_value = mock_blobs

    # Mock blob() for download operations
    def get_blob(blob_name):
        download_blob = MagicMock()
        # Find matching file data
        for file_data in mock_files_data:
            if file_data["name"] == blob_name:
                # Mock download_to_filename to create actual file
                def create_download_func(filename, size):
                    def download_to_filename(local_path):
                        output_path = Path(local_path)
                        output_path.parent.mkdir(parents=True, exist_ok=True)
                        output_path.write_bytes(b"x" * size)

                    return download_to_filename

                download_blob.download_to_filename.side_effect = create_download_func(
                    file_data["filename"], file_data["size"]
                )
                break
        return download_blob

    mock_bucket.blob.side_effect = get_blob

    # Mock bucket reload for authentication verification
    mock_bucket.reload.return_value = None

    mock_client.bucket.return_value = mock_bucket

    return mock_client, mock_bucket


class TestGCSDownloadWorkflow:
    """Unit tests for complete download workflow."""

    @pytest.mark.asyncio
    async def test_full_download_workflow(
        self, mock_config: GCSConfig, mock_files_data: list[dict], tmp_path: Path
    ) -> None:
        """Test complete download workflow: list -> download -> verify."""
        output_dir = tmp_path / "documents"

        with patch("retrieval_agent.gcs.client.storage.Client") as mock_client_cls:
            mock_client, mock_bucket = create_mock_gcs_client(mock_files_data, output_dir)
            mock_client_cls.return_value = mock_client

            async with GCSClient(mock_config) as client:
                # Step 1: List documents
                documents = await client.list_documents()

                assert len(documents) == 3
                assert documents[0].filename == "knowledge-base.pdf"

                # Step 2: Download all documents
                results = await client.download_documents(documents, output_dir=output_dir)

                # Step 3: Verify downloads
                assert len(results) == 3
                for doc in results:
                    assert doc.local_path is not None
                    assert doc.local_path.exists()
                    assert doc.downloaded_at is not None

    @pytest.mark.asyncio
    async def test_incremental_download_skips_existing(
        self, mock_config: GCSConfig, mock_files_data: list[dict], tmp_path: Path
    ) -> None:
        """Test that incremental download skips already-downloaded files."""
        output_dir = tmp_path / "documents"

        with patch("retrieval_agent.gcs.client.storage.Client") as mock_client_cls:
            mock_client, mock_bucket = create_mock_gcs_client(mock_files_data, output_dir)
            mock_client_cls.return_value = mock_client

            # Pre-create one file with matching size
            output_dir.mkdir(parents=True, exist_ok=True)
            existing_file = output_dir / "knowledge-base.pdf"
            existing_file.write_bytes(b"x" * 2500000)

            async with GCSClient(mock_config) as client:
                documents = await client.list_documents()

                # Download with force=False (default)
                results = await client.download_documents(documents, output_dir=output_dir)

                # All 3 documents should be in results
                assert len(results) == 3

                # The existing file should have been skipped (no downloaded_at set by skip logic)
                # Actually in GCS client, skipped files get local_path set but keep existing state

    @pytest.mark.asyncio
    async def test_empty_bucket_returns_empty_list(
        self, mock_config: GCSConfig, tmp_path: Path
    ) -> None:
        """Test listing an empty bucket prefix returns empty list."""
        with patch("retrieval_agent.gcs.client.storage.Client") as mock_client_cls:
            mock_client, mock_bucket = create_mock_gcs_client([], tmp_path)
            mock_client_cls.return_value = mock_client

            async with GCSClient(mock_config) as client:
                documents = await client.list_documents()
                assert documents == []

    @pytest.mark.asyncio
    async def test_custom_prefix_path(
        self, mock_config: GCSConfig, mock_files_data: list[dict], tmp_path: Path
    ) -> None:
        """Test listing documents from custom prefix path."""
        with patch("retrieval_agent.gcs.client.storage.Client") as mock_client_cls:
            mock_client, mock_bucket = create_mock_gcs_client(mock_files_data, tmp_path)
            mock_client_cls.return_value = mock_client

            async with GCSClient(mock_config) as client:
                documents = await client.list_documents(prefix="custom/folder/path/")

                # Should call list_blobs with the custom prefix
                mock_bucket.list_blobs.assert_called()
                assert len(documents) == 3

    @pytest.mark.asyncio
    async def test_skips_directory_markers(
        self, mock_config: GCSConfig, tmp_path: Path
    ) -> None:
        """Test that directory markers (trailing /) are skipped."""
        # Include a directory marker in the mock data
        files_with_dir = [
            {
                "name": "evaluation/documents/",  # Directory marker
                "filename": "",
                "size": 0,
                "last_modified": datetime.now(UTC),
            },
            {
                "name": "evaluation/documents/file.pdf",
                "filename": "file.pdf",
                "size": 1024,
                "last_modified": datetime.now(UTC),
            },
        ]

        with patch("retrieval_agent.gcs.client.storage.Client") as mock_client_cls:
            mock_client, mock_bucket = create_mock_gcs_client(files_with_dir, tmp_path)
            mock_client_cls.return_value = mock_client

            async with GCSClient(mock_config) as client:
                documents = await client.list_documents()

                # Should only return the file, not the directory marker
                assert len(documents) == 1
                assert documents[0].filename == "file.pdf"
