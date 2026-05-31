"""Unit tests for golden dataset loading (US5)."""

import json
from pathlib import Path

import pytest

from retrieval_agent.evaluation.data_model import GoldenDatasetEntry, load_golden_dataset


class TestGoldenDatasetEntry:
    """Tests for GoldenDatasetEntry Pydantic model."""

    def test_valid_entry(self) -> None:
        entry = GoldenDatasetEntry(
            question="What is X?",
            expected_tool_path="sql",
            version="gold-v1",
        )
        assert entry.question == "What is X?"
        assert entry.expected_tool_path == "sql"
        assert entry.tags == []
        assert entry.reference_answer is None

    def test_invalid_tool_path_rejected(self) -> None:
        with pytest.raises(ValueError, match="expected_tool_path"):
            GoldenDatasetEntry(
                question="What is X?",
                expected_tool_path="invalid",
                version="gold-v1",
            )

    def test_version_pattern_validation(self) -> None:
        # Valid patterns
        GoldenDatasetEntry(question="Q", expected_tool_path="sql", version="gold-v1")
        GoldenDatasetEntry(question="Q", expected_tool_path="sql", version="gold-v2-rates")

        # Invalid pattern
        with pytest.raises(ValueError, match="version"):
            GoldenDatasetEntry(question="Q", expected_tool_path="sql", version="v1")

    def test_all_tool_paths(self) -> None:
        for path in ("sql", "graph", "lra", "direct"):
            entry = GoldenDatasetEntry(
                question="Q", expected_tool_path=path, version="gold-v1"
            )
            assert entry.expected_tool_path == path


class TestLoadGoldenDataset:
    """Tests for load_golden_dataset function."""

    def test_parses_valid_jsonl(self, tmp_path: Path) -> None:
        file = tmp_path / "test.jsonl"
        entries = [
            {"question": "Q1", "expected_tool_path": "sql", "version": "gold-v1"},
            {"question": "Q2", "expected_tool_path": "lra", "version": "gold-v1", "tags": ["e2e"]},
        ]
        file.write_text("\n".join(json.dumps(e) for e in entries))

        result = load_golden_dataset(str(file))
        assert len(result) == 2
        assert result[0].question == "Q1"
        assert result[1].tags == ["e2e"]

    def test_rejects_missing_required_fields(self, tmp_path: Path) -> None:
        file = tmp_path / "test.jsonl"
        file.write_text('{"question": "Q1"}\n')  # Missing expected_tool_path and version

        result = load_golden_dataset(str(file))
        assert len(result) == 0  # Invalid line skipped

    def test_invalid_lines_skipped_with_warning(self, tmp_path: Path) -> None:
        file = tmp_path / "test.jsonl"
        lines = [
            '{"question": "Q1", "expected_tool_path": "sql", "version": "gold-v1"}',
            "not valid json",
            '{"question": "Q2", "expected_tool_path": "lra", "version": "gold-v1"}',
        ]
        file.write_text("\n".join(lines))

        result = load_golden_dataset(str(file))
        assert len(result) == 2  # 2 valid, 1 skipped

    def test_empty_file(self, tmp_path: Path) -> None:
        file = tmp_path / "empty.jsonl"
        file.write_text("")

        result = load_golden_dataset(str(file))
        assert len(result) == 0

    def test_nonexistent_file(self) -> None:
        result = load_golden_dataset("/nonexistent/path.jsonl")
        assert len(result) == 0

    def test_blank_lines_skipped(self, tmp_path: Path) -> None:
        file = tmp_path / "test.jsonl"
        lines = [
            '{"question": "Q1", "expected_tool_path": "sql", "version": "gold-v1"}',
            "",
            "",
            '{"question": "Q2", "expected_tool_path": "lra", "version": "gold-v1"}',
        ]
        file.write_text("\n".join(lines))

        result = load_golden_dataset(str(file))
        assert len(result) == 2
