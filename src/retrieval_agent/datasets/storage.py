"""JSONL storage utilities for dataset management.

This module provides utilities for reading, writing, and updating
Pydantic models in JSON Lines format.
"""

import json
import tempfile
from collections.abc import Iterator
from pathlib import Path

from pydantic import BaseModel


def write_samples_jsonl(
    samples: list[BaseModel],
    path: Path,
    append: bool = False,
) -> int:
    """Write samples to JSONL file.

    Args:
        samples: Pydantic models to write.
        path: Output file path.
        append: If True, append to existing file.

    Returns:
        Number of samples written.
    """
    # Ensure parent directory exists
    path.parent.mkdir(parents=True, exist_ok=True)

    mode = "a" if append else "w"
    with path.open(mode, encoding="utf-8") as f:
        for sample in samples:
            json_str = sample.model_dump_json()
            f.write(json_str + "\n")

    return len(samples)


def read_samples_jsonl[T: BaseModel](
    path: Path,
    model: type[T],
) -> list[T]:
    """Read and validate samples from JSONL file.

    Args:
        path: Input file path.
        model: Pydantic model class for validation.

    Returns:
        List of validated model instances.

    Raises:
        FileNotFoundError: If file doesn't exist.
        ValidationError: If any line fails validation.
    """
    if not path.exists():
        raise FileNotFoundError(f"JSONL file not found: {path}")

    samples = []
    with path.open(encoding="utf-8") as f:
        for line_num, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
                sample = model.model_validate(data)  # type: ignore[attr-defined]
                samples.append(sample)
            except json.JSONDecodeError as e:
                raise ValueError(f"Invalid JSON on line {line_num}: {e}") from e

    return samples


def stream_samples_jsonl[T: BaseModel](
    path: Path,
    model: type[T],
) -> Iterator[T]:
    """Stream samples from JSONL file (memory efficient).

    Yields:
        Validated model instances one at a time.

    Raises:
        FileNotFoundError: If file doesn't exist.
    """
    if not path.exists():
        raise FileNotFoundError(f"JSONL file not found: {path}")

    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            data = json.loads(line)
            yield model.model_validate(data)  # type: ignore[attr-defined]


def update_sample_in_jsonl[T: BaseModel](
    path: Path,
    sample_id: str,
    updates: dict,
    model: type[T],
) -> bool:
    """Update a single sample in JSONL file.

    Note: Rewrites entire file (JSONL doesn't support in-place updates).

    Args:
        path: Path to JSONL file.
        sample_id: ID of sample to update.
        updates: Dict of field updates to apply.
        model: Pydantic model class for validation.

    Returns:
        True if sample was found and updated.
    """
    if not path.exists():
        return False

    samples: list[BaseModel] = list(read_samples_jsonl(path, model))
    found = False

    for i, sample in enumerate(samples):
        if getattr(sample, "id", None) == sample_id:
            # Use model_copy to preserve Pydantic validation
            valid_updates = {k: v for k, v in updates.items() if hasattr(sample, k)}
            samples[i] = sample.model_copy(update=valid_updates)
            found = True
            break

    if found:
        # Atomic write: write to temp file then rename
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            suffix=".jsonl",
            dir=path.parent,
            delete=False,
            encoding="utf-8",
        ) as tmp:
            for s in samples:
                tmp.write(s.model_dump_json() + "\n")
            tmp_path = Path(tmp.name)
        tmp_path.replace(path)

    return found


def append_sample_jsonl(
    sample: BaseModel,
    path: Path,
) -> None:
    """Append a single sample to JSONL file.

    Args:
        sample: Pydantic model to append.
        path: Output file path.
    """
    path.parent.mkdir(parents=True, exist_ok=True)

    with path.open("a", encoding="utf-8") as f:
        json_str = sample.model_dump_json()
        f.write(json_str + "\n")


def count_samples_jsonl(path: Path) -> int:
    """Count samples in JSONL file without loading all into memory.

    Args:
        path: Path to JSONL file.

    Returns:
        Number of non-empty lines in file.
    """
    if not path.exists():
        return 0

    count = 0
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                count += 1
    return count
