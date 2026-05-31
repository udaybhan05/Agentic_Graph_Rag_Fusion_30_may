"""Unit tests for evaluation.context_utils.extract_contexts."""

import json

from retrieval_agent.evaluation.context_utils import extract_contexts


def test_flat_list() -> None:
    payload = json.dumps([{"content": "doc A", "score": 0.9}, {"content": "doc B", "score": 0.8}])
    assert extract_contexts(payload) == ["doc A", "doc B"]


def test_wrapped_dict() -> None:
    payload = json.dumps({"results": [{"content": "result 1"}, {"content": "result 2"}]})
    assert extract_contexts(payload) == ["result 1", "result 2"]


def test_nested_json_string() -> None:
    inner = json.dumps({"results": [{"content": "nested doc"}]})
    payload = json.dumps({"content": inner})
    assert extract_contexts(payload) == ["nested doc"]


def test_empty_string() -> None:
    assert extract_contexts("") == []


def test_none_input() -> None:
    assert extract_contexts(None) == []


def test_unparseable_input() -> None:
    assert extract_contexts("not valid json {{{") == []


def test_items_without_content_key_are_skipped() -> None:
    payload = json.dumps([{"text": "no content key"}, {"content": "valid"}])
    assert extract_contexts(payload) == ["valid"]


def test_empty_content_values_are_skipped() -> None:
    payload = json.dumps([{"content": ""}, {"content": "  "}, {"content": "real"}])
    assert extract_contexts(payload) == ["real"]
