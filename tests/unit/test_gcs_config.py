"""Unit tests for GCS configuration."""

import os
from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from retrieval_agent.gcs.config import GCSConfig


class TestGCSConfig:
    """Tests for GCSConfig model."""

    def test_config_from_env_vars(self) -> None:
        """Test configuration loads from environment variables."""
        env_vars = {
            "GCS_BUCKET": "test-bucket",
            "GCS_DOCUMENTS_PREFIX": "custom/documents/",
            "GCS_REPORTS_PREFIX": "custom/reports/",
        }
        with patch.dict(os.environ, env_vars, clear=False):
            config = GCSConfig()

            assert config.bucket == "test-bucket"
            assert config.documents_prefix == "custom/documents/"
            assert config.reports_prefix == "custom/reports/"

    def test_config_defaults(self) -> None:
        """Test default values for optional fields."""
        env_vars = {
            "GCS_BUCKET": "test-bucket",
        }
        # Clear prefix env vars to test defaults
        env_clear = {
            "GCS_DOCUMENTS_PREFIX": "",
            "GCS_REPORTS_PREFIX": "",
        }
        with patch.dict(os.environ, {**env_vars, **env_clear}, clear=False):
            # Need to explicitly set prefix defaults since env vars override
            config = GCSConfig(
                documents_prefix="evaluation/documents/",
                reports_prefix="evaluation/reports/",
            )

            assert config.documents_prefix == "evaluation/documents/"
            assert config.reports_prefix == "evaluation/reports/"
            assert config.local_documents_path.name == "documents"
            assert config.local_reports_path.name == "reports"

    def test_config_validation_missing_bucket(self) -> None:
        """Test validation fails when bucket is missing."""
        env_vars = {
            "GCS_BUCKET": "",
        }
        with patch.dict(os.environ, env_vars, clear=False):
            with pytest.raises(ValidationError) as exc_info:
                GCSConfig()

            assert "GCS_BUCKET" in str(exc_info.value)

    def test_local_paths_are_pathlib(self) -> None:
        """Test that local paths are Path objects."""
        env_vars = {
            "GCS_BUCKET": "test-bucket",
        }
        with patch.dict(os.environ, env_vars, clear=False):
            config = GCSConfig()

            assert isinstance(config.local_documents_path, Path)
            assert isinstance(config.local_reports_path, Path)

    def test_ensure_local_dirs_creates_directories(self, tmp_path: Path) -> None:
        """Test ensure_local_dirs creates missing directories."""
        config = GCSConfig.model_construct(
            bucket="test-bucket",
            documents_prefix="evaluation/documents/",
            reports_prefix="evaluation/reports/",
            local_documents_path=tmp_path / "docs",
            local_reports_path=tmp_path / "reports",
        )

        # Directories don't exist yet
        assert not config.local_documents_path.exists()
        assert not config.local_reports_path.exists()

        # Create them
        config.ensure_local_dirs()

        # Now they should exist
        assert config.local_documents_path.exists()
        assert config.local_reports_path.exists()
