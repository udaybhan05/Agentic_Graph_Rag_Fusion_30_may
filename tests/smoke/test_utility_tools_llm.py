"""Smoke tests for utility tool LLM extraction prompts.

These tests make REAL LLM API calls to verify that the extraction
prompts produce correct structured output. They catch:
- Prompt regressions (edited prompt breaks extraction)
- Model version changes that alter behavior
- Edge cases the prompt doesn't handle

Run explicitly:
    uv run pytest tests/smoke/ -m smoke
    uv run pytest tests/smoke/test_utility_tools_llm.py -m smoke -v

Requirements:
    - Valid LLM credentials (Vertex AI ADC or API key)
    - Network access to LLM API
    - Network access to Frankfurter API (currency tests)
"""

import pytest

pytestmark = pytest.mark.smoke


# ---------------------------------------------------------------------------
# Currency Converter - LLM param extraction
# ---------------------------------------------------------------------------
class TestCurrencyConverterLLM:
    """Verify LLM correctly extracts currency conversion parameters."""

    @pytest.mark.asyncio
    async def test_standard_conversion(self):
        """Standard query: 'convert 100 USD to EUR'."""
        from retrieval_agent.tools.definitions.utility.currency_converter import (
            _extract_params,
        )

        params = await _extract_params("convert 100 USD to EUR")
        assert params.amount == 100.0
        assert params.from_currency == "USD"
        assert params.to_currency == "EUR"

    @pytest.mark.asyncio
    async def test_natural_language_currencies(self):
        """Natural language names: 'dollars', 'euros'."""
        from retrieval_agent.tools.definitions.utility.currency_converter import (
            _extract_params,
        )

        params = await _extract_params(
            "how much is 50 dollars in euros"
        )
        assert params.amount == 50.0
        assert params.from_currency == "USD"
        assert params.to_currency == "EUR"

    @pytest.mark.asyncio
    async def test_slang_currencies(self):
        """Slang/colloquial: 'bucks', 'quid'."""
        from retrieval_agent.tools.definitions.utility.currency_converter import (
            _extract_params,
        )

        params = await _extract_params("convert 200 bucks to quid")
        assert params.amount == 200.0
        assert params.from_currency == "USD"
        assert params.to_currency == "GBP"

    @pytest.mark.asyncio
    async def test_implicit_amount(self):
        """No amount specified should default to 1."""
        from retrieval_agent.tools.definitions.utility.currency_converter import (
            _extract_params,
        )

        params = await _extract_params("euro to yen exchange rate")
        assert params.amount == 1.0
        assert params.from_currency == "EUR"
        assert params.to_currency == "JPY"

    @pytest.mark.asyncio
    async def test_indian_rupees(self):
        """Regional currency: rupees -> INR."""
        from retrieval_agent.tools.definitions.utility.currency_converter import (
            _extract_params,
        )

        params = await _extract_params(
            "convert 1000 rupees to dollars"
        )
        assert params.amount == 1000.0
        assert params.from_currency == "INR"
        assert params.to_currency == "USD"

    @pytest.mark.asyncio
    async def test_large_amount_with_commas(self):
        """Amounts with commas/formatting."""
        from retrieval_agent.tools.definitions.utility.currency_converter import (
            _extract_params,
        )

        params = await _extract_params(
            "convert 1,500,000 yen to pounds"
        )
        assert params.amount == 1500000.0
        assert params.from_currency == "JPY"
        assert params.to_currency == "GBP"

    @pytest.mark.asyncio
    async def test_full_tool_end_to_end(self):
        """Full tool invocation: LLM extraction + Frankfurter API."""
        from retrieval_agent.tools.definitions.utility import (
            currency_converter_tool,
        )

        result = await currency_converter_tool.ainvoke(
            {"query": "convert 100 USD to EUR"}
        )

        assert "error" not in result
        assert result["from_currency"] == "USD"
        assert result["to_currency"] == "EUR"
        assert result["original_amount"] == 100.0
        assert result["converted_amount"] > 0
        assert result["exchange_rate"] > 0
        assert "rate_date" in result


# ---------------------------------------------------------------------------
# Date/Time - LLM timezone extraction
# ---------------------------------------------------------------------------
class TestDateTimeLLM:
    """Verify LLM correctly resolves timezones from natural language."""

    @pytest.mark.asyncio
    async def test_simple_city(self):
        """Simple city name: 'Tokyo'."""
        from retrieval_agent.tools.definitions.utility.date_time import (
            _extract_timezone,
        )

        params = await _extract_timezone("What time is it in Tokyo?")
        assert params.timezone == "Asia/Tokyo"

    @pytest.mark.asyncio
    async def test_timezone_abbreviation(self):
        """Abbreviation: 'EST' -> America/New_York."""
        from retrieval_agent.tools.definitions.utility.date_time import (
            _extract_timezone,
        )

        params = await _extract_timezone("current time in EST")
        assert params.timezone == "America/New_York"

    @pytest.mark.asyncio
    async def test_landmark(self):
        """Landmark: 'Eiffel Tower' -> Europe/Paris."""
        from retrieval_agent.tools.definitions.utility.date_time import (
            _extract_timezone,
        )

        params = await _extract_timezone(
            "what time is it at the Eiffel Tower"
        )
        assert params.timezone == "Europe/Paris"
        assert params.note  # Should explain the resolution

    @pytest.mark.asyncio
    async def test_company_hq(self):
        """Company HQ: 'Google headquarters' -> America/Los_Angeles."""
        from retrieval_agent.tools.definitions.utility.date_time import (
            _extract_timezone,
        )

        params = await _extract_timezone(
            "time at Google headquarters"
        )
        assert params.timezone == "America/Los_Angeles"

    @pytest.mark.asyncio
    async def test_country_capital(self):
        """Country: 'India' -> Asia/Kolkata."""
        from retrieval_agent.tools.definitions.utility.date_time import (
            _extract_timezone,
        )

        params = await _extract_timezone("current time in India")
        assert params.timezone == "Asia/Kolkata"

    @pytest.mark.asyncio
    async def test_ambiguous_defaults_to_utc(self):
        """Truly ambiguous query should fall back to UTC."""
        from retrieval_agent.tools.definitions.utility.date_time import (
            _extract_timezone,
        )

        params = await _extract_timezone("what time is it")
        assert params.timezone == "UTC"

    @pytest.mark.asyncio
    async def test_full_tool_end_to_end(self):
        """Full tool invocation: LLM extraction + datetime lookup."""
        from retrieval_agent.tools.definitions.utility import (
            get_current_datetime_tool,
        )

        result = await get_current_datetime_tool.ainvoke(
            {"query": "What time is it in Paris?"}
        )

        assert "error" not in result
        assert result["timezone"] == "Europe/Paris"
        assert "date" in result
        assert "time" in result
        assert "day_of_week" in result


# ---------------------------------------------------------------------------
# Summarize - LLM style detection + summarization
# ---------------------------------------------------------------------------
class TestSummarizeLLM:
    """Verify LLM correctly detects style and produces summaries."""

    SAMPLE_TEXT = (
        "Artificial intelligence has transformed many industries. "
        "In healthcare, AI helps diagnose diseases earlier and more "
        "accurately. In finance, it detects fraud and automates trading. "
        "Transportation benefits from self-driving vehicles and route "
        "optimization. Education uses AI for personalized learning paths. "
        "However, concerns about job displacement, bias in algorithms, "
        "and data privacy remain significant challenges that society "
        "must address."
    )

    @pytest.mark.asyncio
    async def test_concise_summary(self):
        """Plain text should produce a concise summary."""
        from retrieval_agent.tools.definitions.utility import (
            summarize_text_tool,
        )

        result = await summarize_text_tool.ainvoke(
            {"query": self.SAMPLE_TEXT}
        )

        assert "error" not in result
        assert len(result["summary"]) > 0
        assert len(result["summary"]) < len(self.SAMPLE_TEXT)
        assert result["style"] in ("concise", "detailed", "bullets")

    @pytest.mark.asyncio
    async def test_bullet_style_detection(self):
        """Explicit bullet request should be detected."""
        from retrieval_agent.tools.definitions.utility import (
            summarize_text_tool,
        )

        result = await summarize_text_tool.ainvoke(
            {"query": f"give me bullet points: {self.SAMPLE_TEXT}"}
        )

        assert "error" not in result
        assert result["style"] == "bullets"
        # Bullet summaries typically contain bullet markers
        assert any(
            marker in result["summary"]
            for marker in ["-", "*", "•", "1."]
        )

    @pytest.mark.asyncio
    async def test_detailed_style_detection(self):
        """Explicit detailed request should be detected."""
        from retrieval_agent.tools.definitions.utility import (
            summarize_text_tool,
        )

        result = await summarize_text_tool.ainvoke(
            {
                "query": (
                    f"detailed summary of this: {self.SAMPLE_TEXT}"
                )
            }
        )

        assert "error" not in result
        assert result["style"] == "detailed"
        # Detailed summaries should be longer than concise
        assert len(result["summary"]) > 50

    @pytest.mark.asyncio
    async def test_preserves_metadata(self):
        """Should return metadata alongside summary."""
        from retrieval_agent.tools.definitions.utility import (
            summarize_text_tool,
        )

        result = await summarize_text_tool.ainvoke(
            {"query": self.SAMPLE_TEXT}
        )

        assert "original_length" in result
        assert result["original_length"] == len(self.SAMPLE_TEXT)
        assert "model" in result
        assert result["truncated"] is False
