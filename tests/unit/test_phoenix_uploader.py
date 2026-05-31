"""Unit tests for Phoenix uploader functionality."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

pytest.importorskip("phoenix", reason="requires 'observability' extras (phoenix)")

from retrieval_agent.datasets.phoenix_uploader import PhoenixUploader


class TestPhoenixUploaderInit:
    """Tests for PhoenixUploader initialization."""

    def test_default_url(self) -> None:
        """Test default Phoenix URL when env var is not set."""
        # Remove the env var entirely to test the default fallback

        with patch.dict("os.environ", {}, clear=True):
            # Restore only essential env vars but not OBSERVABILITY__ENDPOINT
            uploader = PhoenixUploader()
            assert uploader.phoenix_url == "http://localhost:6006"

    def test_custom_url(self) -> None:
        """Test custom Phoenix URL."""
        uploader = PhoenixUploader(phoenix_url="http://custom:9999")
        assert uploader.phoenix_url == "http://custom:9999"

    def test_url_from_env(self) -> None:
        """Test Phoenix URL from environment variable."""
        with patch.dict("os.environ", {"OBSERVABILITY__ENDPOINT": "http://env:8888"}):
            uploader = PhoenixUploader()
            assert uploader.phoenix_url == "http://env:8888"


class TestPhoenixUploaderBaseUrl:
    """Tests for base URL handling."""

    def test_strips_v1_traces_suffix(self) -> None:
        """Test that /v1/traces suffix is stripped."""
        uploader = PhoenixUploader(phoenix_url="http://localhost:6006/v1/traces")
        assert uploader._get_base_url() == "http://localhost:6006"

    def test_strips_trailing_slash(self) -> None:
        """Test that trailing slash is stripped."""
        uploader = PhoenixUploader(phoenix_url="http://localhost:6006/")
        assert uploader._get_base_url() == "http://localhost:6006"

    def test_handles_clean_url(self) -> None:
        """Test that clean URL is returned as-is."""
        uploader = PhoenixUploader(phoenix_url="http://localhost:6006")
        assert uploader._get_base_url() == "http://localhost:6006"


class TestPhoenixUploaderDeleteDataset:
    """Tests for delete_dataset method."""

    @pytest.mark.asyncio
    async def test_delete_success(self) -> None:
        """Test successful dataset deletion."""
        uploader = PhoenixUploader(phoenix_url="http://localhost:6006")

        mock_response = MagicMock()
        mock_response.status_code = 204

        with patch("httpx.AsyncClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.delete.return_value = mock_response
            mock_instance.__aenter__.return_value = mock_instance
            mock_instance.__aexit__.return_value = None
            mock_client.return_value = mock_instance

            result = await uploader.delete_dataset("dataset-123")

            assert result is True
            mock_instance.delete.assert_called_once_with(
                "http://localhost:6006/v1/datasets/dataset-123"
            )

    @pytest.mark.asyncio
    async def test_delete_failure_not_found(self) -> None:
        """Test dataset deletion when not found."""
        uploader = PhoenixUploader(phoenix_url="http://localhost:6006")

        mock_response = MagicMock()
        mock_response.status_code = 404

        with patch("httpx.AsyncClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.delete.return_value = mock_response
            mock_instance.__aenter__.return_value = mock_instance
            mock_instance.__aexit__.return_value = None
            mock_client.return_value = mock_instance

            result = await uploader.delete_dataset("nonexistent")

            assert result is False

    @pytest.mark.asyncio
    async def test_delete_exception_handled(self) -> None:
        """Test that exceptions during deletion are handled gracefully."""
        uploader = PhoenixUploader(phoenix_url="http://localhost:6006")

        with patch("httpx.AsyncClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.delete.side_effect = Exception("Connection error")
            mock_instance.__aenter__.return_value = mock_instance
            mock_instance.__aexit__.return_value = None
            mock_client.return_value = mock_instance

            result = await uploader.delete_dataset("dataset-123")

            assert result is False


class TestPhoenixUploaderGetDatasetByName:
    """Tests for _get_dataset_by_name method."""

    @pytest.mark.asyncio
    async def test_finds_existing_dataset(self) -> None:
        """Test finding a dataset by name."""
        uploader = PhoenixUploader()

        with patch.object(
            uploader,
            "list_datasets",
            return_value=[
                {"id": "id-1", "name": "dataset-1"},
                {"id": "id-2", "name": "dataset-2"},
            ],
        ):
            result = await uploader._get_dataset_by_name("dataset-2")

            assert result is not None
            assert result["id"] == "id-2"
            assert result["name"] == "dataset-2"

    @pytest.mark.asyncio
    async def test_returns_none_for_missing(self) -> None:
        """Test returning None for non-existent dataset."""
        uploader = PhoenixUploader()

        with patch.object(
            uploader,
            "list_datasets",
            return_value=[{"id": "id-1", "name": "dataset-1"}],
        ):
            result = await uploader._get_dataset_by_name("nonexistent")

            assert result is None


class TestPhoenixUploaderUploadReplace:
    """Tests for upload with replace_existing=True."""

    @pytest.mark.asyncio
    async def test_upload_replace_deletes_existing(self) -> None:
        """Test that upload with replace=True deletes existing dataset first."""
        uploader = PhoenixUploader()

        # Mock the dataset
        mock_dataset = MagicMock()
        mock_dataset.name = "test-dataset"
        mock_dataset.samples = []
        mock_dataset.to_phoenix_format.return_value = ([], [])
        mock_dataset.description = "Test"
        mock_dataset.version = "1.0"

        # Mock the Phoenix client
        mock_client = MagicMock()
        mock_px_dataset = MagicMock()
        mock_px_dataset.id = "new-id"
        mock_client.datasets.create_dataset.return_value = mock_px_dataset

        with (
            patch.object(uploader, "check_exists", return_value=True),
            patch.object(
                uploader,
                "_get_dataset_by_name",
                return_value={"id": "old-id", "name": "test-dataset"},
            ),
            patch.object(uploader, "delete_dataset", return_value=True) as mock_delete,
            patch.object(uploader, "_get_client", return_value=mock_client),
        ):
            result = await uploader.upload(mock_dataset, replace_existing=True)

            # Verify delete was called
            mock_delete.assert_called_once_with("old-id")

            # Verify create was called
            mock_client.datasets.create_dataset.assert_called_once()

            assert result == "new-id"

    @pytest.mark.asyncio
    async def test_upload_replace_fails_if_delete_fails(self) -> None:
        """Test that upload fails if delete fails."""
        uploader = PhoenixUploader()

        mock_dataset = MagicMock()
        mock_dataset.name = "test-dataset"

        with (
            patch.object(uploader, "check_exists", return_value=True),
            patch.object(
                uploader,
                "_get_dataset_by_name",
                return_value={"id": "old-id", "name": "test-dataset"},
            ),
            patch.object(uploader, "delete_dataset", return_value=False),
        ):
            with pytest.raises(RuntimeError, match="Failed to delete existing"):
                await uploader.upload(mock_dataset, replace_existing=True)

    @pytest.mark.asyncio
    async def test_upload_without_replace_raises_if_exists(self) -> None:
        """Test that upload without replace raises error if dataset exists."""
        uploader = PhoenixUploader()

        mock_dataset = MagicMock()
        mock_dataset.name = "test-dataset"

        with patch.object(uploader, "check_exists", return_value=True):
            with pytest.raises(ValueError, match="already exists"):
                await uploader.upload(mock_dataset, replace_existing=False)
