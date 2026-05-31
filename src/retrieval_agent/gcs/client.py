"""GCS client for file operations.

Provides authenticated access to Google Cloud Storage for downloading documents
and uploading reports using Application Default Credentials.
"""

import asyncio
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import structlog

from .config import GCSConfig
from .operations import SourceDocument, UploadResult

try:
    from google.cloud import storage
    from google.cloud.storage import Bucket
except ImportError as e:
    raise ImportError("GCS dependencies not installed. Install with: uv sync --extra gcs") from e


logger = structlog.get_logger(__name__)


class GCSClient:
    """Client for GCS file operations.

    Uses Application Default Credentials (ADC) for authentication.
    No explicit credentials needed - relies on gcloud auth.

    Example:
        >>> config = GCSConfig()
        >>> async with GCSClient(config) as client:
        ...     documents = await client.list_documents()
        ...     await client.download_documents(documents)
    """

    def __init__(self, config: GCSConfig) -> None:
        """Initialize the GCS client.

        Args:
            config: GCS configuration with bucket and prefix paths.
        """
        self.config = config
        self._client: storage.Client | None = None
        self._bucket: Bucket | None = None
        self._is_authenticated = False
        self._max_retries = 3
        self._retry_delay = 1.0  # seconds

    @property
    def is_authenticated(self) -> bool:
        """Check if the client is authenticated."""
        return self._is_authenticated

    async def authenticate(self) -> None:
        """Initialize GCS client with ADC.

        Uses Application Default Credentials - no explicit auth needed.

        Raises:
            Exception: If GCS client initialization fails.
        """
        try:
            logger.info("gcs_authenticating", bucket=self.config.bucket)

            # Run sync client creation in executor
            loop = asyncio.get_running_loop()
            client = await loop.run_in_executor(None, storage.Client)
            self._client = client
            bucket = await loop.run_in_executor(None, client.bucket, self.config.bucket)
            self._bucket = bucket

            # Verify bucket exists and is accessible
            await loop.run_in_executor(None, bucket.reload)

            self._is_authenticated = True
            logger.info("gcs_authenticated", bucket=self.config.bucket)

        except Exception as e:
            self._is_authenticated = False
            logger.error("gcs_auth_failed", error=str(e))
            raise

    async def close(self) -> None:
        """Close the client and clear state."""
        if self._client is not None:
            self._client.close()
        self._client = None
        self._bucket = None
        self._is_authenticated = False
        logger.debug("gcs_client_closed")

    async def __aenter__(self) -> "GCSClient":
        """Async context manager entry."""
        await self.authenticate()
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        """Async context manager exit."""
        await self.close()

    async def _ensure_authenticated(self) -> None:
        """Ensure the client is authenticated before operations."""
        if not self._is_authenticated:
            await self.authenticate()

    def _get_client(self) -> storage.Client:
        """Get the storage client, raising if not authenticated."""
        if self._client is None:
            raise RuntimeError("GCS client not authenticated")
        return self._client

    def _get_bucket(self) -> Bucket:
        """Get the bucket, raising if not authenticated."""
        if self._bucket is None:
            raise RuntimeError("GCS client not authenticated")
        return self._bucket

    async def list_documents(self, prefix: str | None = None) -> list[SourceDocument]:
        """List documents in the GCS bucket.

        Args:
            prefix: GCS prefix path. Defaults to config.documents_prefix.

        Returns:
            List of SourceDocument objects with file metadata.
        """
        await self._ensure_authenticated()

        full_prefix = prefix or self.config.documents_prefix
        # Ensure prefix ends with /
        if full_prefix and not full_prefix.endswith("/"):
            full_prefix += "/"

        logger.info("gcs_listing_documents", bucket=self.config.bucket, prefix=full_prefix)

        loop = asyncio.get_running_loop()
        bucket = self._get_bucket()
        blobs = await loop.run_in_executor(
            None, lambda: list(bucket.list_blobs(prefix=full_prefix))
        )

        documents = []
        for blob in blobs:
            # Skip "directories" (objects ending with /)
            if blob.name.endswith("/"):
                continue

            # Extract filename from full path
            filename = Path(blob.name).name

            # Get metadata
            last_modified = blob.updated or datetime.now(UTC)
            if last_modified.tzinfo is None:
                last_modified = last_modified.replace(tzinfo=UTC)

            doc = SourceDocument(
                filename=filename,
                item_id=blob.name,  # Use full GCS path as item_id
                size_bytes=blob.size or 0,
                last_modified=last_modified,
            )
            documents.append(doc)

        logger.info("gcs_documents_listed", count=len(documents))
        return documents

    async def download_document(
        self,
        document: SourceDocument,
        output_dir: Path | None = None,
        force: bool = False,
    ) -> SourceDocument:
        """Download a single document from GCS.

        Args:
            document: The document to download.
            output_dir: Local directory for downloaded file.
            force: If True, re-download even if file exists locally.

        Returns:
            The SourceDocument with updated local_path and downloaded_at.
        """
        await self._ensure_authenticated()

        output_dir = output_dir or self.config.local_documents_path
        output_dir.mkdir(parents=True, exist_ok=True)

        local_path = output_dir / document.filename

        # Check if download is needed
        if not force and not document.needs_download(local_path):
            logger.info(
                "gcs_document_skipped",
                filename=document.filename,
                reason="already_exists",
            )
            document.local_path = local_path
            return document

        logger.info(
            "gcs_downloading_document",
            filename=document.filename,
            size_mb=f"{document.size_mb:.2f}",
        )

        start_time = time.time()

        # Download the blob
        loop = asyncio.get_running_loop()
        blob = self._get_bucket().blob(document.item_id)

        await loop.run_in_executor(None, blob.download_to_filename, str(local_path))

        elapsed = time.time() - start_time
        document.mark_downloaded(local_path)

        logger.info(
            "gcs_document_downloaded",
            filename=document.filename,
            size_mb=f"{document.size_mb:.2f}",
            elapsed_s=f"{elapsed:.2f}",
        )

        return document

    async def download_documents(
        self,
        documents: list[SourceDocument] | None = None,
        output_dir: Path | None = None,
        force: bool = False,
    ) -> list[SourceDocument]:
        """Download multiple documents from GCS.

        Args:
            documents: List of documents to download. If None, lists and downloads all.
            output_dir: Local directory for downloaded files.
            force: If True, re-download even if files exist locally.

        Returns:
            List of SourceDocuments with updated local paths.
        """
        if documents is None:
            documents = await self.list_documents()

        results = []
        for doc in documents:
            try:
                result = await self.download_document(doc, output_dir, force)
                results.append(result)
            except Exception as e:
                logger.error(
                    "gcs_document_download_failed",
                    filename=doc.filename,
                    error=str(e),
                )
                # Continue with other documents
                results.append(doc)

        return results

    async def upload_report(
        self,
        local_path: Path,
        prefix: str | None = None,
        remote_filename: str | None = None,
    ) -> UploadResult:
        """Upload a report file to GCS.

        Args:
            local_path: Path to the local file to upload.
            prefix: GCS prefix path. Defaults to config.reports_prefix.
            remote_filename: Filename in GCS. Defaults to local filename.

        Returns:
            UploadResult with upload details.

        Raises:
            FileNotFoundError: If local file doesn't exist.
        """
        await self._ensure_authenticated()

        if not local_path.exists():
            raise FileNotFoundError(f"Local file not found: {local_path}")

        full_prefix = prefix or self.config.reports_prefix
        # Ensure prefix ends with /
        if full_prefix and not full_prefix.endswith("/"):
            full_prefix += "/"

        filename = remote_filename or local_path.name
        blob_name = f"{full_prefix}{filename}"

        logger.info(
            "gcs_uploading_report",
            local_path=str(local_path),
            blob_name=blob_name,
        )

        start_time = time.time()
        file_size = local_path.stat().st_size

        # Upload the file
        loop = asyncio.get_running_loop()
        blob = self._get_bucket().blob(blob_name)

        await loop.run_in_executor(None, blob.upload_from_filename, str(local_path))

        elapsed = time.time() - start_time

        # Generate GCS URI
        web_url = f"gs://{self.config.bucket}/{blob_name}"

        upload_result = UploadResult(
            filename=filename,
            item_id=blob_name,
            size_bytes=file_size,
            web_url=web_url,
        )

        logger.info(
            "gcs_report_uploaded",
            filename=filename,
            size_mb=f"{upload_result.size_mb:.2f}",
            elapsed_s=f"{elapsed:.2f}",
            blob_name=blob_name,
        )

        return upload_result
