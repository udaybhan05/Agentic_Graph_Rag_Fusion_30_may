"""Guard for the ``cache_control`` annotation gate.

The agent's ``_build_cached_system_message`` only fires when the effective
model actually accepts Anthropic's ``cache_control: {type: ephemeral}``.
Annotating the system prompt for a non-Anthropic route trips Vertex's
Gemini endpoint with an INVALID_ARGUMENT 400 (see correlation
``72728464-0940-4bb8-976e-336884b5d6cf``).

We rely on LiteLLM's ``litellm_provider`` registry field as the
discriminator — substring-matching on the model id is too brittle
(``claude`` in a custom endpoint / future Anthropic model family without
``claude`` in the name). These tests verify the mapping holds for every
model we actually route to today.
"""

from __future__ import annotations

from retrieval_agent.graph.nodes.agent import _supports_anthropic_cache_control


class TestSupportsAnthropicCacheControl:
    def test_anthropic_via_vertex_claude_sonnet(self) -> None:
        assert _supports_anthropic_cache_control("vertex_ai/claude-sonnet-4-6") is True

    def test_anthropic_via_vertex_claude_haiku(self) -> None:
        assert _supports_anthropic_cache_control("vertex_ai/claude-haiku-4-5") is True

    def test_native_anthropic_claude(self) -> None:
        assert _supports_anthropic_cache_control("anthropic/claude-sonnet-4-6") is True

    def test_vertex_gemini_flash_rejected(self) -> None:
        # The headline fix — Gemini must NOT get a cache_control annotation.
        assert _supports_anthropic_cache_control("vertex_ai/gemini-2.5-flash") is False

    def test_vertex_gemini_pro_rejected(self) -> None:
        assert _supports_anthropic_cache_control("vertex_ai/gemini-2.5-pro") is False

    def test_openai_gpt_rejected(self) -> None:
        # OpenAI has prompt caching but via a separate `cached_content` field,
        # not the Anthropic `cache_control` annotation.
        assert _supports_anthropic_cache_control("gpt-4o") is False

    def test_unknown_model_defaults_to_false(self) -> None:
        # Safer default — a typo or deprecated id turns caching off
        # (correct, slower), never on (broken).
        assert _supports_anthropic_cache_control("totally-made-up-model-xyz") is False

    def test_empty_string_defaults_to_false(self) -> None:
        assert _supports_anthropic_cache_control("") is False
