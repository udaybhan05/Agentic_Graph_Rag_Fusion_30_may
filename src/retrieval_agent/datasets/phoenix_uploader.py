"""Upload curated datasets to Phoenix."""

import asyncio
import os

import httpx
import structlog

from retrieval_agent.datasets.data_model import GoldenDataset
from retrieval_agent.observability.url_utils import strip_otlp_path

logger = structlog.get_logger()


class PhoenixUploader:
    """Upload curated datasets to Phoenix for experiment tracking."""

    def __init__(
        self,
        phoenix_url: str | None = None,
    ):
        """Initialize with Phoenix connection.

        Args:
            phoenix_url: Phoenix endpoint URL. Uses OBSERVABILITY__ENDPOINT
                         environment variable if not provided.
        """
        self.phoenix_url = phoenix_url or os.environ.get(
            "OBSERVABILITY__ENDPOINT", "http://localhost:6006"
        )
        self._client = None

    def _get_base_url(self) -> str:
        """Get Phoenix base URL (strip /v1/traces suffix if present)."""
        return strip_otlp_path(self.phoenix_url).rstrip("/")

    def _get_client(self):
        """Lazy initialization of Phoenix client."""
        if self._client is None:
            from phoenix.client import Client

            self._client = Client(base_url=self._get_base_url())
        return self._client

    async def _get_dataset_by_name(self, name: str) -> dict | None:
        """Get dataset info by name.

        Args:
            name: Dataset name to find.

        Returns:
            Dataset dict with id, name, created_at or None if not found.
        """
        datasets = await self.list_datasets()
        for ds in datasets:
            if ds.get("name") == name:
                return ds
        return None

    async def delete_dataset(self, dataset_id: str) -> bool:
        """Delete dataset by ID using REST API.

        Phoenix Python client doesn't expose delete, so we use REST directly.

        Args:
            dataset_id: Phoenix dataset ID to delete.

        Returns:
            True if deletion succeeded (HTTP 204).
        """
        url = f"{self._get_base_url()}/v1/datasets/{dataset_id}"

        try:
            async with httpx.AsyncClient() as client:
                response = await client.delete(url)
                success = response.status_code == 204

                if success:
                    logger.info("dataset_deleted", dataset_id=dataset_id)
                else:
                    logger.warning(
                        "dataset_delete_failed",
                        dataset_id=dataset_id,
                        status_code=response.status_code,
                    )

                return success
        except Exception as e:
            logger.error("dataset_delete_error", dataset_id=dataset_id, error=str(e))
            return False

    async def upload(
        self,
        dataset: GoldenDataset,
        replace_existing: bool = False,
    ) -> str:
        """Upload dataset to Phoenix.

        Args:
            dataset: GoldenDataset to upload.
            replace_existing: If True, replace dataset with same name.

        Returns:
            Phoenix dataset ID.

        Raises:
            ValueError: If dataset exists and replace_existing=False.
        """
        client = self._get_client()

        # Check if dataset exists
        exists = await self.check_exists(dataset.name)
        if exists:
            if not replace_existing:
                raise ValueError(
                    f"Dataset '{dataset.name}' already exists. Use replace_existing=True to overwrite."
                )
            # Delete existing dataset before creating new one
            existing_dataset = await self._get_dataset_by_name(dataset.name)
            if existing_dataset and existing_dataset.get("id"):
                deleted = await self.delete_dataset(existing_dataset["id"])
                if not deleted:
                    raise RuntimeError(
                        f"Failed to delete existing dataset '{dataset.name}' for replacement"
                    )
                logger.info("deleted_existing_dataset", name=dataset.name)

        # Convert to Phoenix format
        inputs, outputs = dataset.to_phoenix_format()

        logger.info(
            "uploading_dataset",
            name=dataset.name,
            samples=len(inputs),
            replace=replace_existing,
        )

        try:
            # Create per-sample metadata (sample ID for provenance)
            sample_metadata = [
                {
                    "sample_id": sample.id,
                    "category": sample.category,
                    "difficulty": sample.difficulty,
                }
                for sample in dataset.samples
            ]

            # Create dataset in Phoenix
            # Wrapped in to_thread because Phoenix client is synchronous
            px_dataset = await asyncio.to_thread(
                client.datasets.create_dataset,
                name=dataset.name,
                inputs=inputs,
                outputs=outputs,
                metadata=sample_metadata,
                dataset_description=dataset.description or f"Golden dataset v{dataset.version}",
            )

            dataset_id = str(px_dataset.id) if hasattr(px_dataset, "id") else dataset.name

            logger.info(
                "dataset_uploaded",
                name=dataset.name,
                dataset_id=dataset_id,
            )

            return dataset_id

        except Exception as e:
            logger.error(
                "upload_failed",
                name=dataset.name,
                error=str(e),
            )
            raise

    async def check_exists(self, name: str) -> bool:
        """Check if dataset with name already exists in Phoenix.

        Args:
            name: Dataset name to check.

        Returns:
            True if dataset exists.
        """
        try:
            datasets = await self.list_datasets()
            return any(d.get("name") == name for d in datasets)
        except Exception as e:
            logger.warning("check_exists_failed", dataset_name=name, error=str(e))
            return False

    async def list_datasets(self) -> list[dict]:
        """List all datasets in Phoenix project.

        Returns:
            List of dataset metadata dicts.
        """
        client = self._get_client()

        try:
            datasets = await asyncio.to_thread(client.datasets.list)
            result = []
            for d in datasets:
                # Handle both dict and object responses from Phoenix
                if isinstance(d, dict):
                    result.append(
                        {
                            "id": str(d.get("id", "")),
                            "name": d.get("name", ""),
                            "created_at": str(d.get("created_at", "")),
                        }
                    )
                else:
                    result.append(
                        {
                            "id": str(d.id) if hasattr(d, "id") else "",
                            "name": d.name if hasattr(d, "name") else "",
                            "created_at": str(d.created_at) if hasattr(d, "created_at") else "",
                        }
                    )
            return result
        except Exception as e:
            logger.error("list_datasets_failed", error=str(e))
            return []
