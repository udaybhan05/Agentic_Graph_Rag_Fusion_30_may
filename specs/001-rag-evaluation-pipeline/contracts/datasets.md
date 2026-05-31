# Contract: Datasets Module

**Module**: `src/retrieval_agent/datasets/`

## Overview

The datasets module handles synthetic Q&A generation, silver→gold curation, JSONL storage, and Phoenix upload.

---

## SyntheticGenerator

**File**: `generator.py`

```python
from pathlib import Path
from retrieval_agent.datasets.data_model import SilverSample, DatasetGenerationConfig

class SyntheticGenerator:
    """Generate synthetic Q&A pairs using RAGAS TestsetGenerator."""

    def __init__(self, config: DatasetGenerationConfig):
        """
        Initialize generator.

        Args:
            config: Generation configuration (model, target count, paths)
        """

    async def generate(self) -> list[SilverSample]:
        """
        Generate synthetic samples from documents.

        Process:
        1. Load documents from config.documents_path
        2. Initialize RAGAS TestsetGenerator
        3. Generate testset with target size
        4. Convert to SilverSample objects
        5. Save to config.output_path

        Returns:
            List of generated SilverSample objects

        Note:
            Uses default_query_distribution for variety:
            - 50% SingleHopSpecific (simple factual)
            - 25% MultiHopAbstract (reasoning)
            - 25% MultiHopSpecific (multi-hop)
        """

    async def generate_from_documents(
        self,
        documents: list,  # langchain Document objects
        target_count: int = 200,
    ) -> list[SilverSample]:
        """Generate from pre-loaded documents (for testing)."""
```

---

## DatasetCurator

**File**: `curator.py`

```python
from pathlib import Path
from typing import Callable
from retrieval_agent.datasets.data_model import (
    SilverSample,
    GoldSample,
    SampleCategory,
)

class DatasetCurator:
    """Curate silver samples to gold dataset."""

    def __init__(
        self,
        silver_path: Path,
        gold_path: Path,
    ):
        """
        Initialize curator with file paths.

        Args:
            silver_path: Path to silver JSONL file
            gold_path: Path to gold JSONL file (created if not exists)
        """

    def load_pending_samples(self) -> list[SilverSample]:
        """Load samples with status='pending'."""

    def get_stats(self) -> dict:
        """
        Get curation statistics.

        Returns:
            {
                "total": int,
                "pending": int,
                "approved": int,
                "rejected": int,
                "category_distribution": dict[str, int],
            }
        """

    def approve_sample(
        self,
        sample_id: str,
        category: SampleCategory,
        reviewer: str | None = None,
    ) -> bool:
        """
        Approve a sample with category.

        Updates silver file and appends to gold file.

        Returns:
            True if successful
        """

    def reject_sample(
        self,
        sample_id: str,
        reason: str,
        reviewer: str | None = None,
    ) -> bool:
        """
        Reject a sample with reason.

        Updates silver file only.

        Returns:
            True if successful
        """

    def export_gold_dataset(self) -> list[GoldSample]:
        """Export all approved samples as GoldSample objects."""
```

---

## JSONLStorage

**File**: `storage.py`

```python
from pathlib import Path
from typing import TypeVar, Iterator
from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

def write_samples_jsonl(
    samples: list[BaseModel],
    path: Path,
    append: bool = False,
) -> int:
    """
    Write samples to JSONL file.

    Args:
        samples: Pydantic models to write
        path: Output file path
        append: If True, append to existing file

    Returns:
        Number of samples written
    """

def read_samples_jsonl(
    path: Path,
    model: type[T],
) -> list[T]:
    """
    Read and validate samples from JSONL file.

    Args:
        path: Input file path
        model: Pydantic model class for validation

    Returns:
        List of validated model instances

    Raises:
        FileNotFoundError: If file doesn't exist
        ValidationError: If any line fails validation
    """

def stream_samples_jsonl(
    path: Path,
    model: type[T],
) -> Iterator[T]:
    """
    Stream samples from JSONL file (memory efficient).

    Yields:
        Validated model instances one at a time
    """

def update_sample_in_jsonl(
    path: Path,
    sample_id: str,
    updates: dict,
    model: type[T],
) -> bool:
    """
    Update a single sample in JSONL file.

    Note: Rewrites entire file (JSONL doesn't support in-place updates).

    Returns:
        True if sample was found and updated
    """
```

---

## PhoenixUploader

**File**: `phoenix_uploader.py`

```python
from retrieval_agent.datasets.data_model import GoldenDataset

class PhoenixUploader:
    """Upload curated datasets to Phoenix."""

    def __init__(
        self,
        phoenix_url: str | None = None,
    ):
        """Initialize with Phoenix connection."""

    async def upload(
        self,
        dataset: GoldenDataset,
        replace_existing: bool = False,
    ) -> str:
        """
        Upload dataset to Phoenix.

        Args:
            dataset: GoldenDataset to upload
            replace_existing: If True, replace dataset with same name

        Returns:
            Phoenix dataset ID

        Raises:
            ValueError: If dataset exists and replace_existing=False
        """

    async def check_exists(self, name: str) -> bool:
        """Check if dataset with name already exists in Phoenix."""

    async def list_datasets(self) -> list[dict]:
        """List all datasets in Phoenix project."""
```

---

## CLI Interfaces

### Generate Synthetic Dataset

**File**: `scripts/generate_synthetic_dataset.py`

```python
"""
CLI for generating synthetic Q&A dataset.

Usage:
    uv run python scripts/generate_synthetic_dataset.py --docs ./knowledge_base
    uv run python scripts/generate_synthetic_dataset.py --docs ./docs --count 200
    uv run python scripts/generate_synthetic_dataset.py --docs ./docs --output data/silver/gen.jsonl

Arguments:
    --docs          Path to knowledge base documents (required)
    --count         Target sample count (default: 200)
    --output        Output JSONL path (default: data/silver/generated.jsonl)
    --model         LLM model (default: gpt-4o-mini)

Output:
    Writes JSONL file with generated SilverSample objects.
    Prints summary of generation including category distribution.
"""
```

### Curate Dataset

**File**: `scripts/curate_dataset.py`

```python
"""
CLI for interactive dataset curation.

Usage:
    uv run python scripts/curate_dataset.py
    uv run python scripts/curate_dataset.py --silver data/silver/gen.jsonl
    uv run python scripts/curate_dataset.py --gold data/gold/curated.jsonl

Arguments:
    --silver        Path to silver JSONL (default: data/silver/generated.jsonl)
    --gold          Path to gold JSONL (default: data/gold/curated.jsonl)
    --reviewer      Reviewer name for audit trail

Interactive Flow:
    1. Load pending samples
    2. For each sample, display:
       - Question
       - Expected Answer
       - Source references
    3. Prompt for action:
       - [a] Approve (then select category)
       - [r] Reject (then enter reason)
       - [s] Skip (review later)
       - [q] Quit (save progress)
    4. Show running stats after each decision

Categories for approval:
    - factual
    - reasoning
    - comparison
    - procedural
    - clarification
    - multi-hop
"""
```

### Upload to Phoenix

**File**: `scripts/upload_dataset_to_phoenix.py`

```python
"""
CLI for uploading dataset to Phoenix.

Usage:
    uv run python scripts/upload_dataset_to_phoenix.py
    uv run python scripts/upload_dataset_to_phoenix.py --name gold-v1
    uv run python scripts/upload_dataset_to_phoenix.py --replace

Arguments:
    --gold          Path to gold JSONL (default: data/gold/curated.jsonl)
    --name          Dataset name in Phoenix (default: gold-dataset-{date})
    --replace       Replace existing dataset with same name
    --validate      Validate dataset meets success criteria before upload

Output:
    Prints Phoenix dataset URL on success.
    If --validate, prints any issues before upload.
"""
```

---

## Usage Example

```python
from retrieval_agent.datasets.generator import SyntheticGenerator
from retrieval_agent.datasets.curator import DatasetCurator
from retrieval_agent.datasets.phoenix_uploader import PhoenixUploader
from retrieval_agent.datasets.data_model import DatasetGenerationConfig, GoldenDataset

# 1. Generate synthetic samples
config = DatasetGenerationConfig(
    documents_path="./knowledge_base",
    target_samples=200,
    output_path="data/silver/generated.jsonl",
)
generator = SyntheticGenerator(config)
silver_samples = await generator.generate()

# 2. Curate samples (programmatic example)
curator = DatasetCurator(
    silver_path=Path("data/silver/generated.jsonl"),
    gold_path=Path("data/gold/curated.jsonl"),
)
curator.approve_sample("sample-123", category="factual")
curator.reject_sample("sample-456", reason="Ambiguous question")

# 3. Export and upload
gold_samples = curator.export_gold_dataset()
dataset = GoldenDataset(
    name="gold-dataset-v1",
    samples=gold_samples,
)

# Validate before upload
issues = dataset.validate_completeness()
if issues:
    print(f"Validation failed: {issues}")
else:
    uploader = PhoenixUploader()
    dataset_id = await uploader.upload(dataset)
    print(f"Uploaded: {dataset_id}")
```
