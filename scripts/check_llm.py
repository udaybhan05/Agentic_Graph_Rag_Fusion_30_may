#!/usr/bin/env python3
"""Test LLM connectivity and configuration.

Usage:
    # Test with current config (from settings.yaml / env vars)
    uv run python scripts/check_llm.py

    # Test specific model
    GENERATION__MODEL=vertex_ai/gemini-2.5-flash uv run python scripts/check_llm.py
    GENERATION__MODEL=gemini/gemini-2.5-flash GOOGLE_API_KEY=xxx uv run python scripts/check_llm.py

Exit codes:
    0 - Success
    1 - LLM call failed
"""

import asyncio
import importlib
import os
import sys

import litellm


def print_config() -> tuple[str, str, str]:
    """Print current LLM configuration. Returns (model, project, location)."""
    # Try to load from settings.yaml first, fallback to env vars
    model = os.environ.get("GENERATION__MODEL", "vertex_ai/gemini-2.5-flash")
    project = os.environ.get("GOOGLE_CLOUD_PROJECT", "")
    location = os.environ.get("GOOGLE_CLOUD_LOCATION", "europe-west4")

    try:
        sys.path.insert(0, "src")
        # Dynamic import - runs from project root
        config_module = importlib.import_module("retrieval_agent.core.config")
        settings = config_module.get_settings()
        model = settings.generation.model
        project = settings.generation.google.project or project
        location = settings.generation.google.location or location
    except (ImportError, AttributeError):
        pass  # Use env var defaults

    print("=" * 60)
    print("LLM Configuration Test")
    print("=" * 60)
    print(f"Model:              {model}")

    if model.startswith("vertex_ai/"):
        print(f"GCP Project:        {project or '(from ADC)'}")
        print(f"GCP Location:       {location}")
        print("Auth:               Application Default Credentials (ADC)")
    elif model.startswith("gemini/"):
        api_key = os.environ.get("GOOGLE_API_KEY", "")
        print(f"API Key:            {'***' + api_key[-4:] if api_key else '(not set)'}")
    elif model.startswith("gpt") or model.startswith("openai/"):
        api_key = os.environ.get("OPENAI_API_KEY", "")
        print(f"API Key:            {'***' + api_key[-4:] if api_key else '(not set)'}")
    elif "claude" in model or model.startswith("anthropic/"):
        api_key = os.environ.get("ANTHROPIC_API_KEY", "")
        print(f"API Key:            {'***' + api_key[-4:] if api_key else '(not set)'}")

    print("=" * 60)
    return model, project, location


async def check_llm(model: str, project: str = "", location: str = "europe-west4") -> bool:
    """Check LLM connectivity."""
    kwargs: dict = {}

    # Configure Vertex AI if needed
    if model.startswith("vertex_ai/"):
        if project:
            litellm.vertex_project = project
            kwargs["vertex_project"] = project
        litellm.vertex_location = location
        kwargs["vertex_location"] = location

    print(f"\nTesting: {model}")
    print("-" * 40)

    try:
        response = await litellm.acompletion(
            model=model,
            messages=[
                {"role": "user", "content": "Say 'LLM test successful' in exactly those words."}
            ],
            max_tokens=20,
            temperature=0,
            **kwargs,
        )

        answer = response.choices[0].message.content  # type: ignore[union-attr]
        tokens = response.usage.total_tokens if response.usage else "N/A"  # type: ignore[union-attr]

        print("✅ SUCCESS")
        print(f"   Response: {answer}")
        print(f"   Tokens:   {tokens}")
        return True

    except Exception as e:
        error_msg = str(e)
        print("❌ FAILED")
        print(f"   Error: {error_msg[:200]}")

        # Provide helpful hints
        if "404" in error_msg and "not found" in error_msg.lower():
            print("\n💡 Hint: Vertex AI API may not be enabled on your GCP project.")
            print("   Ask your GCP admin to run:")
            print(
                "   gcloud services enable aiplatform.googleapis.com --project=$GOOGLE_CLOUD_PROJECT"
            )
        elif "API key" in error_msg:
            print("\n💡 Hint: Set the appropriate API key environment variable.")
        elif "credentials" in error_msg.lower() or "authentication" in error_msg.lower():
            print("\n💡 Hint: Run 'gcloud auth application-default login' to authenticate.")

        return False


async def _async_main() -> None:
    """Run the LLM test (async)."""
    model, project, location = print_config()
    success = await check_llm(model, project, location)
    sys.exit(0 if success else 1)


def main() -> None:
    """Entry point for check-llm command."""
    asyncio.run(_async_main())


if __name__ == "__main__":
    main()
