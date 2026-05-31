#!/usr/bin/env python3
"""Upload a golden dataset JSONL file to GCS.

Usage:
    uv run python scripts/upload_golden_to_gcs.py data/golden/gold-v1-e2e.jsonl
"""

import argparse
import sys
from pathlib import Path

import yaml


def _get_gcs_bucket() -> str:
    """Read GCS bucket from evaluation.yaml config."""
    config_paths = [
        Path(__file__).parent.parent / "configs" / "evaluation.yaml",
        Path.cwd() / "configs" / "evaluation.yaml",
    ]
    for path in config_paths:
        if path.exists():
            with path.open() as f:
                config = yaml.safe_load(f)
            return config.get("gcs", {}).get("bucket", "")
    return ""


def main() -> None:
    parser = argparse.ArgumentParser(description="Upload golden dataset to GCS")
    parser.add_argument("file", help="Path to local JSONL file")
    parser.add_argument("--bucket", default="", help="GCS bucket (overrides evaluation.yaml)")
    args = parser.parse_args()

    local_path = Path(args.file)
    if not local_path.exists():
        print(f"ERROR: File not found: {local_path}")
        sys.exit(1)

    bucket_name = args.bucket or _get_gcs_bucket()
    if not bucket_name:
        print("ERROR: No GCS bucket configured. Set gcs.bucket in evaluation.yaml or use --bucket")
        sys.exit(1)

    gcs_path = f"golden-datasets/{local_path.name}"

    try:
        from google.cloud import storage

        client = storage.Client()
        bucket = client.bucket(bucket_name)
        blob = bucket.blob(gcs_path)
        blob.upload_from_filename(str(local_path))
        print(f"Uploaded {local_path} -> gs://{bucket_name}/{gcs_path}")
    except Exception as e:
        print(f"ERROR: Upload failed: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
