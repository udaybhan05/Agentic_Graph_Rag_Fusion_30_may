"""Unit tests for GCS client with mocked google-cloud-storage API."""

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from retrieval_agent.gcs.client import GCSClient
from retrieval_agent.gcs.config import GCSConfig


@pytest.fixture
def mock_config(tmp_path: Path) -> GCSConfig:
    """Create a mock GCS configuration."""
    return GCSConfig.model_construct(
        bucket="test-bucket",
        documents_prefix="evaluation/documents/",
        reports_prefix="evaluation/reports/",
        local_documents_path=tmp_path / "documents",
        local_reports_path=tmp_path / "reports",
    )


def create_mock_gcs_client():
    """Create a mock GCS client with bucket."""
    mock_client = MagicMock()
    mock_bucket = MagicMock()

    mock_client.bucket.return_value = mock_bucket

    return mock_client, mock_bucket


class TestGCSClientAuthentication:
    """Tests for GCSClient authentication."""

    @pytest.mark.asyncio
    async def test_authenticate_success(self, mock_config: GCSConfig) -> None:
        """Test successful authentication with ADC."""
        with patch("retrieval_agent.gcs.client.storage.Client") as mock_client_cls:
            mock_client, mock_bucket = create_mock_gcs_client()
            mock_client_cls.return_value = mock_client

            client = GCSClient(mock_config)
            await client.authenticate()

            # Verify client was created
            mock_client_cls.assert_called_once()

            # Verify bucket was accessed
            mock_client.bucket.assert_called_once_with("test-bucket")

            assert client.is_authenticated is True

    @pytest.mark.asyncio
    async def test_authenticate_failure(self, mock_config: GCSConfig) -> None:
        """Test authentication failure handling."""
        with patch("retrieval_agent.gcs.client.storage.Client") as mock_client_cls:
            mock_client_cls.side_effect = Exception("Authentication failed")

            client = GCSClient(mock_config)

            with pytest.raises(Exception, match="Authentication failed") as exc_info:
                await client.authenticate()

            assert "Authentication failed" in str(exc_info.value)
            assert client.is_authenticated is False

    @pytest.mark.asyncio
    async def test_auto_authenticate_on_operation(self, mock_config: GCSConfig) -> None:
        """Test that operations trigger authentication if not authenticated."""
        with patch("retrieval_agent.gcs.client.storage.Client") as mock_client_cls:
            mock_client, mock_bucket = create_mock_gcs_client()
            mock_bucket.list_blobs.return_value = []
            mock_client_cls.return_value = mock_client

            client = GCSClient(mock_config)

            # Client should not be authenticated yet
            assert client.is_authenticated is False

            # Operation should trigger authentication
            await client.list_documents()

            # Now client should be authenticated
            assert client.is_authenticated is True


class TestGCSClientSession:
    """Tests for GCSClient session management."""

    @pytest.mark.asyncio
    async def test_context_manager(self, mock_config: GCSConfig) -> None:
        """Test client works as async context manager."""
        with patch("retrieval_agent.gcs.client.storage.Client") as mock_client_cls:
            mock_client, mock_bucket = create_mock_gcs_client()
            mock_client_cls.return_value = mock_client

            async with GCSClient(mock_config) as client:
                assert client.is_authenticated is True

    @pytest.mark.asyncio
    async def test_close_clears_state(self, mock_config: GCSConfig) -> None:
        """Test that close() clears client state."""
        with patch("retrieval_agent.gcs.client.storage.Client") as mock_client_cls:
            mock_client, mock_bucket = create_mock_gcs_client()
            mock_client_cls.return_value = mock_client

            client = GCSClient(mock_config)
            await client.authenticate()
            assert client.is_authenticated is True

            await client.close()
            assert client.is_authenticated is False


class TestGCSClientListDocuments:
    """Tests for listing documents."""

    @pytest.mark.asyncio
    async def test_list_documents_success(self, mock_config: GCSConfig) -> None:
        """Test listing documents returns SourceDocument objects."""
        with patch("retrieval_agent.gcs.client.storage.Client") as mock_client_cls:
            mock_client, mock_bucket = create_mock_gcs_client()
            mock_client_cls.return_value = mock_client

            # Create mock blob
            mock_blob = MagicMock()
            mock_blob.name = "evaluation/documents/test.pdf"
            mock_blob.size = 1024
            mock_blob.updated = datetime(2025, 1, 15, 10, 0, 0, tzinfo=UTC)

            mock_bucket.list_blobs.return_value = [mock_blob]

            client = GCSClient(mock_config)
            documents = await client.list_documents()

            assert len(documents) == 1
            assert documents[0].filename == "test.pdf"
            assert documents[0].item_id == "evaluation/documents/test.pdf"
            assert documents[0].size_bytes == 1024

    @pytest.mark.asyncio
    async def test_list_documents_skips_directories(self, mock_config: GCSConfig) -> None:
        """Test listing documents skips directory markers."""
        with patch("retrieval_agent.gcs.client.storage.Client") as mock_client_cls:
            mock_client, mock_bucket = create_mock_gcs_client()
            mock_client_cls.return_value = mock_client

            # Create mock directory marker
            mock_dir = MagicMock()
            mock_dir.name = "evaluation/documents/"
            mock_dir.size = 0
            mock_dir.updated = datetime.now(UTC)

            # Create mock file blob
            mock_blob = MagicMock()
            mock_blob.name = "evaluation/documents/test.pdf"
            mock_blob.size = 1024
            mock_blob.updated = datetime.now(UTC)

            mock_bucket.list_blobs.return_value = [mock_dir, mock_blob]

            client = GCSClient(mock_config)
            documents = await client.list_documents()

            # Should only return the file, not the directory
            assert len(documents) == 1
            assert documents[0].filename == "test.pdf"


class TestGCSClientDownload:
    """Tests for downloading documents."""

    @pytest.mark.asyncio
    async def test_download_document_success(self, mock_config: GCSConfig, tmp_path: Path) -> None:
        """Test downloading a document."""
        with patch("retrieval_agent.gcs.client.storage.Client") as mock_client_cls:
            mock_client, mock_bucket = create_mock_gcs_client()
            mock_client_cls.return_value = mock_client

            # Create mock blob for download
            mock_blob = MagicMock()

            def mock_download(filename):
                Path(filename).write_text("test content")

            mock_blob.download_to_filename.side_effect = mock_download
            mock_bucket.blob.return_value = mock_blob

            client = GCSClient(mock_config)

            from retrieval_agent.gcs.operations import SourceDocument

            doc = SourceDocument(
                filename="test.pdf",
                item_id="evaluation/documents/test.pdf",
                size_bytes=1024,
                last_modified=datetime.now(UTC),
            )

            # Create output directory
            output_dir = tmp_path / "downloads"
            output_dir.mkdir()

            result = await client.download_document(doc, output_dir=output_dir, force=True)

            assert result.local_path == output_dir / "test.pdf"
            assert result.downloaded_at is not None
            assert result.local_path.exists()


class TestGCSClientUpload:
    """Tests for uploading reports."""

    @pytest.mark.asyncio
    async def test_upload_report_success(self, mock_config: GCSConfig, tmp_path: Path) -> None:
        """Test uploading a report."""
        with patch("retrieval_agent.gcs.client.storage.Client") as mock_client_cls:
            mock_client, mock_bucket = create_mock_gcs_client()
            mock_client_cls.return_value = mock_client

            # Create mock blob for upload
            mock_blob = MagicMock()
            mock_bucket.blob.return_value = mock_blob

            # Create local file to upload
            local_file = tmp_path / "report.md"
            local_file.write_text("# Test Report")

            client = GCSClient(mock_config)
            result = await client.upload_report(local_file)

            assert result.filename == "report.md"
            assert result.item_id == "evaluation/reports/report.md"
            assert result.web_url == "gs://test-bucket/evaluation/reports/report.md"
            assert result.size_bytes == local_file.stat().st_size

    @pytest.mark.asyncio
    async def test_upload_report_file_not_found(self, mock_config: GCSConfig) -> None:
        """Test upload raises error for non-existent file."""
        with patch("retrieval_agent.gcs.client.storage.Client") as mock_client_cls:
            mock_client, mock_bucket = create_mock_gcs_client()
            mock_client_cls.return_value = mock_client

            client = GCSClient(mock_config)

            with pytest.raises(FileNotFoundError):
                await client.upload_report(Path("/nonexistent/file.md"))

    @pytest.mark.asyncio
    async def test_upload_report_custom_filename(
        self, mock_config: GCSConfig, tmp_path: Path
    ) -> None:
        """Test uploading with custom remote filename."""
        with patch("retrieval_agent.gcs.client.storage.Client") as mock_client_cls:
            mock_client, mock_bucket = create_mock_gcs_client()
            mock_client_cls.return_value = mock_client

            mock_blob = MagicMock()
            mock_bucket.blob.return_value = mock_blob

            local_file = tmp_path / "temp.md"
            local_file.write_text("# Temp Report")

            client = GCSClient(mock_config)
            result = await client.upload_report(local_file, remote_filename="custom-report-2025.md")

            assert result.filename == "custom-report-2025.md"
            assert result.item_id == "evaluation/reports/custom-report-2025.md"
