"""GCS configuration.

Configuration for Google Cloud Storage integration using Application Default Credentials.
"""

import os
from pathlib import Path
from typing import Self

from pydantic import BaseModel, Field, model_validator


class GCSConfig(BaseModel):
    """Configuration for GCS integration.

    Authentication uses Application Default Credentials (ADC).
    No explicit credentials needed - relies on gcloud auth.

    Environment Variables:
        GCS_BUCKET: GCS bucket name (required).
        GCS_DOCUMENTS_PREFIX: Path prefix for source documents.
        GCS_REPORTS_PREFIX: Path prefix for reports.

    Attributes:
        bucket: GCS bucket name.
        documents_prefix: Path prefix for source documents.
        reports_prefix: Path prefix for reports.
        local_documents_path: Local directory for downloaded documents.
        local_reports_path: Local directory for generated reports.
    """

    # GCS settings (from env vars)
    bucket: str = Field(
        default_factory=lambda: os.environ.get("GCS_BUCKET", ""),
        description="GCS bucket name",
    )
    documents_prefix: str = Field(
        default_factory=lambda: os.environ.get("GCS_DOCUMENTS_PREFIX", "raw_evaluation_data/"),
        description="Path prefix for source documents",
    )
    reports_prefix: str = Field(
        default_factory=lambda: os.environ.get("GCS_REPORTS_PREFIX", "evaluation/reports/"),
        description="Path prefix for reports",
    )

    # Local paths
    local_documents_path: Path = Field(
        default=Path("data/documents"),
        description="Local directory for downloaded documents",
    )
    local_reports_path: Path = Field(
        default=Path("data/reports"),
        description="Local directory for generated reports",
    )

    model_config = {"frozen": False}

    @model_validator(mode="after")
    def validate_bucket(self) -> Self:
        """Validate that bucket is configured."""
        if not self.bucket:
            raise ValueError("GCS_BUCKET environment variable must be set")
        return self

    def is_configured(self) -> bool:
        """Check if GCS is properly configured."""
        return bool(self.bucket)

    def ensure_local_dirs(self) -> None:
        """Create local directories if they don't exist."""
        self.local_documents_path.mkdir(parents=True, exist_ok=True)
        self.local_reports_path.mkdir(parents=True, exist_ok=True)
