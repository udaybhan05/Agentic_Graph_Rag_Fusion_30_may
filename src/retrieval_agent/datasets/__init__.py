"""Golden Dataset module.

This module provides tools for creating, curating, and managing
synthetic Q&A datasets for RAG evaluation.

Submodules:
    - generator: RAGAS TestsetGenerator wrapper for synthetic Q&A generation
    - curator: Silver-to-gold curation workflow
    - storage: JSONL file utilities
    - phoenix_uploader: Upload datasets to Phoenix
    - data_model: Dataset data types
"""

from retrieval_agent.datasets.curator import DatasetCurator
from retrieval_agent.datasets.data_model import (
    DatasetGenerationConfig,
    DifficultyLevel,
    GoldenDataset,
    GoldSample,
    SampleCategory,
    SampleStatus,
    SilverSample,
)
from retrieval_agent.datasets.generator import SyntheticGenerator
from retrieval_agent.datasets.phoenix_uploader import PhoenixUploader
from retrieval_agent.datasets.storage import (
    append_sample_jsonl,
    count_samples_jsonl,
    read_samples_jsonl,
    stream_samples_jsonl,
    update_sample_in_jsonl,
    write_samples_jsonl,
)

__all__ = [
    # Data models
    "DatasetGenerationConfig",
    "DifficultyLevel",
    "GoldSample",
    "GoldenDataset",
    "SampleCategory",
    "SampleStatus",
    "SilverSample",
    # Storage utilities
    "append_sample_jsonl",
    "count_samples_jsonl",
    "read_samples_jsonl",
    "stream_samples_jsonl",
    "update_sample_in_jsonl",
    "write_samples_jsonl",
    # Core components
    "DatasetCurator",
    "SyntheticGenerator",
    "PhoenixUploader",
]
