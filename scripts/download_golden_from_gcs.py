#!/usr/bin/env python3
"""Download a golden dataset from GCS to data/golden/.

Usage:
    uv run python scripts/download_golden_from_gcs.py gold-v1-e2e.jsonl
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
    parser = argparse.ArgumentParser(description="Download golden dataset from GCS")
    parser.add_argument("filename", help="Filename to download (e.g. gold-v1-e2e.jsonl)")
    parser.add_argument("--bucket", default="", help="GCS bucket (overrides evaluation.yaml)")
    parser.add_argument(
        "--output-dir",
        default="data/golden",
        help="Local directory to save to (default: data/golden/)",
    )
    args = parser.parse_args()

    bucket_name = args.bucket or _get_gcs_bucket()
    if not bucket_name:
        print("ERROR: No GCS bucket configured. Set gcs.bucket in evaluation.yaml or use --bucket")
        sys.exit(1)

    gcs_path = f"golden-datasets/{args.filename}"
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    local_path = output_dir / args.filename

    try:
        from google.cloud import storage

        client = storage.Client()
        bucket = client.bucket(bucket_name)
        blob = bucket.blob(gcs_path)
        blob.download_to_filename(str(local_path))
        print(f"Downloaded gs://{bucket_name}/{gcs_path} -> {local_path}")
    except Exception as e:
        print(f"ERROR: Download failed: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
