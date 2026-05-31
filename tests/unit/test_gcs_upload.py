"""Unit tests for GCS upload workflow with mocked google-cloud-storage API."""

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


def create_mock_gcs_client():
    """Create a mock GCS client with bucket."""
    mock_client = MagicMock()
    mock_bucket = MagicMock()

    # Mock bucket reload for authentication verification
    mock_bucket.reload.return_value = None

    mock_client.bucket.return_value = mock_bucket

    return mock_client, mock_bucket


class TestGCSUploadWorkflow:
    """Unit tests for complete upload workflow."""

    @pytest.mark.asyncio
    async def test_full_upload_workflow(
        self, mock_config: GCSConfig, tmp_path: Path
    ) -> None:
        """Test complete upload workflow: create local file -> upload -> verify."""
        with patch("retrieval_agent.gcs.client.storage.Client") as mock_client_cls:
            mock_client, mock_bucket = create_mock_gcs_client()
            mock_client_cls.return_value = mock_client

            # Configure mock blob for upload
            mock_blob = MagicMock()
            mock_bucket.blob.return_value = mock_blob

            # Create local report file
            reports_dir = tmp_path / "reports"
            reports_dir.mkdir(parents=True, exist_ok=True)
            local_report = reports_dir / "test-report.md"
            local_report.write_text("""# Model Comparison Report

## Summary
| Model | Faithfulness | Relevancy | Cost |
|-------|--------------|-----------|------|
| GPT-4o | 0.88 | 0.90 | $0.25 |
| Gemini | 0.85 | 0.92 | $0.05 |

## Recommendations
Gemini offers the best cost-performance ratio.
""")

            async with GCSClient(mock_config) as client:
                result = await client.upload_report(local_report)

                # Verify upload result
                assert result.filename == "test-report.md"
                assert result.item_id == "evaluation/reports/test-report.md"
                assert result.web_url == "gs://test-bucket/evaluation/reports/test-report.md"
                assert result.size_bytes == local_report.stat().st_size

                # Verify blob methods were called
                mock_bucket.blob.assert_called_with("evaluation/reports/test-report.md")
                mock_blob.upload_from_filename.assert_called_once()

    @pytest.mark.asyncio
    async def test_upload_with_custom_prefix(
        self, mock_config: GCSConfig, tmp_path: Path
    ) -> None:
        """Test upload to custom GCS prefix."""
        with patch("retrieval_agent.gcs.client.storage.Client") as mock_client_cls:
            mock_client, mock_bucket = create_mock_gcs_client()
            mock_client_cls.return_value = mock_client

            mock_blob = MagicMock()
            mock_bucket.blob.return_value = mock_blob

            local_report = tmp_path / "report.md"
            local_report.write_text("# Report")

            async with GCSClient(mock_config) as client:
                result = await client.upload_report(
                    local_report, prefix="custom/reports/2026/"
                )

                # Verify the custom prefix was used
                mock_bucket.blob.assert_called_with("custom/reports/2026/report.md")
                assert result.item_id == "custom/reports/2026/report.md"

    @pytest.mark.asyncio
    async def test_upload_with_custom_filename(
        self, mock_config: GCSConfig, tmp_path: Path
    ) -> None:
        """Test upload with custom remote filename."""
        with patch("retrieval_agent.gcs.client.storage.Client") as mock_client_cls:
            mock_client, mock_bucket = create_mock_gcs_client()
            mock_client_cls.return_value = mock_client

            mock_blob = MagicMock()
            mock_bucket.blob.return_value = mock_blob

            local_report = tmp_path / "temp-report.md"
            local_report.write_text("# Report")

            async with GCSClient(mock_config) as client:
                result = await client.upload_report(
                    local_report,
                    remote_filename="comparison-report-2026-02-13-143022.md",
                )

                assert result.filename == "comparison-report-2026-02-13-143022.md"
                mock_bucket.blob.assert_called_with(
                    "evaluation/reports/comparison-report-2026-02-13-143022.md"
                )

    @pytest.mark.asyncio
    async def test_upload_large_file(
        self, mock_config: GCSConfig, tmp_path: Path
    ) -> None:
        """Test upload of a larger report file."""
        with patch("retrieval_agent.gcs.client.storage.Client") as mock_client_cls:
            mock_client, mock_bucket = create_mock_gcs_client()
            mock_client_cls.return_value = mock_client

            mock_blob = MagicMock()
            mock_bucket.blob.return_value = mock_blob

            # Create a larger report (100KB)
            local_report = tmp_path / "large-report.md"
            content = "# Large Report\n\n" + "Sample content line.\n" * 10000
            local_report.write_text(content)

            async with GCSClient(mock_config) as client:
                result = await client.upload_report(local_report)

                assert result.size_bytes == local_report.stat().st_size
                assert result.size_bytes > 100000  # > 100KB

    @pytest.mark.asyncio
    async def test_upload_nonexistent_file_raises_error(
        self, mock_config: GCSConfig, tmp_path: Path
    ) -> None:
        """Test upload raises FileNotFoundError for non-existent file."""
        with patch("retrieval_agent.gcs.client.storage.Client") as mock_client_cls:
            mock_client, mock_bucket = create_mock_gcs_client()
            mock_client_cls.return_value = mock_client

            async with GCSClient(mock_config) as client:
                with pytest.raises(FileNotFoundError):
                    await client.upload_report(tmp_path / "nonexistent.md")

    @pytest.mark.asyncio
    async def test_upload_web_url_format(
        self, mock_config: GCSConfig, tmp_path: Path
    ) -> None:
        """Test that web_url follows gs:// URI format."""
        with patch("retrieval_agent.gcs.client.storage.Client") as mock_client_cls:
            mock_client, mock_bucket = create_mock_gcs_client()
            mock_client_cls.return_value = mock_client

            mock_blob = MagicMock()
            mock_bucket.blob.return_value = mock_blob

            local_report = tmp_path / "report.md"
            local_report.write_text("# Report")

            async with GCSClient(mock_config) as client:
                result = await client.upload_report(local_report)

                # Verify GCS URI format
                assert result.web_url.startswith("gs://")
                assert "test-bucket" in result.web_url
                assert "evaluation/reports/report.md" in result.web_url
