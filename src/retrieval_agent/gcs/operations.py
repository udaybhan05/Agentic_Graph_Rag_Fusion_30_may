"""GCS operations and data models.

Data models for GCS file operations and helper functions.
"""

from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field


class SourceDocument(BaseModel):
    """Metadata for a source document in GCS.

    Represents a PDF file that will be used for synthetic dataset generation.

    Attributes:
        filename: Document filename (e.g., 'knowledge-base.pdf').
        item_id: GCS blob path (e.g., 'evaluation/documents/file.pdf').
        size_bytes: File size in bytes.
        last_modified: Last modification timestamp (UTC).
        local_path: Local file path after download.
        downloaded_at: When file was downloaded.
    """

    # Identity
    filename: str = Field(..., description="Document filename (e.g., 'knowledge-base.pdf')")
    item_id: str = Field(..., description="GCS blob path")

    # Metadata
    size_bytes: int = Field(..., ge=0, description="File size in bytes")
    last_modified: datetime = Field(..., description="Last modification timestamp (UTC)")

    # Local state
    local_path: Path | None = Field(None, description="Local file path after download")
    downloaded_at: datetime | None = Field(None, description="When file was downloaded")

    model_config = {"frozen": False}

    @property
    def size_mb(self) -> float:
        """File size in megabytes."""
        return self.size_bytes / (1024 * 1024)

    @property
    def is_downloaded(self) -> bool:
        """Check if file exists locally."""
        return self.local_path is not None and self.local_path.exists()

    def needs_download(self, local_path: Path) -> bool:
        """Check if file should be downloaded (doesn't exist or size mismatch).

        Implements FR-005: skip download if local file matches remote.

        Args:
            local_path: The local path where the file would be stored.

        Returns:
            True if the file needs to be downloaded, False if it can be skipped.
        """
        if not local_path.exists():
            return True
        return local_path.stat().st_size != self.size_bytes

    def mark_downloaded(self, local_path: Path) -> None:
        """Mark the document as downloaded.

        Args:
            local_path: The local path where the file was saved.
        """
        self.local_path = local_path
        self.downloaded_at = datetime.now(UTC)


class UploadResult(BaseModel):
    """Result of uploading a file to GCS.

    Attributes:
        filename: The uploaded filename.
        item_id: GCS blob path of the uploaded file.
        size_bytes: File size in bytes.
        web_url: GCS URI (gs://bucket/path) or signed URL.
        uploaded_at: When the file was uploaded.
    """

    filename: str = Field(..., description="The uploaded filename")
    item_id: str = Field(..., description="GCS blob path")
    size_bytes: int = Field(..., ge=0, description="File size in bytes")
    web_url: str | None = Field(None, description="GCS URI (gs://bucket/path)")
    uploaded_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="When the file was uploaded",
    )

    @property
    def size_mb(self) -> float:
        """File size in megabytes."""
        return self.size_bytes / (1024 * 1024)
