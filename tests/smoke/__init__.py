"""Smoke tests - real LLM calls for prompt regression testing.

These tests hit actual LLM APIs and are gated behind @pytest.mark.smoke.
Run them explicitly:

    uv run pytest tests/smoke/ -m smoke

They verify that LLM extraction prompts produce correct structured output
for representative queries. Not run in CI or on every commit.
"""
