"""Google Cloud Storage integration for RAG evaluation.

This module provides GCS client and configuration for downloading
source documents and uploading evaluation reports.

Example:
    >>> from retrieval_agent.gcs import GCSClient, GCSConfig
    >>> config = GCSConfig()  # Loads from GCS_BUCKET env var
    >>> async with GCSClient(config) as client:
    ...     documents = await client.list_documents()
    ...     await client.download_documents(documents)
"""

from .client import GCSClient
from .config import GCSConfig
from .operations import SourceDocument, UploadResult

__all__ = [
    "GCSClient",
    "GCSConfig",
    "SourceDocument",
    "UploadResult",
]
