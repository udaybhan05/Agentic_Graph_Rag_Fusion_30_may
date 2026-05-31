"""Currency converter tool — structured parameters + Frankfurter API.

The agent provides amount, from_currency, and to_currency directly via
native function calling. No internal LLM extraction needed — the agent
LLM already excels at parsing "convert 100 dollars to euros" into
structured params when given the right schema with clear field descriptions.

Uses the Frankfurter API (European Central Bank data). No API key required.

Previous design used an internal LLM call to extract structured params
from a natural language query, adding ~1-2s latency and redundant cost.
"""

from typing import Any

import httpx
import structlog
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

logger = structlog.get_logger()

_DEFAULT_API_BASE_URL = "https://api.frankfurter.dev/v1"
_DEFAULT_TIMEOUT = 10.0


class CurrencyConverterInput(BaseModel):
    """Input schema for the currency converter tool.

    The agent fills these fields via native function calling.
    The field descriptions guide the agent on expected values.
    """

    amount: float = Field(
        default=1.0,
        description="The amount to convert. Defaults to 1 if not specified.",
    )
    from_currency: str = Field(
        description=(
            "Source currency as ISO 4217 code (3 letters). "
            "Common: USD (dollars), EUR (euros), GBP (pounds/sterling), "
            "JPY (yen), INR (rupees), CNY (yuan/renminbi), CHF (Swiss franc), "
            "AUD (Australian dollar), CAD (Canadian dollar)."
        ),
    )
    to_currency: str = Field(
        description=(
            "Target currency as ISO 4217 code (3 letters). "
            "Same codes as from_currency. If the user doesn't specify, "
            "default to USD."
        ),
    )


async def _convert_currency(
    amount: float = 1.0,
    from_currency: str = "USD",
    to_currency: str = "EUR",
) -> dict[str, Any]:
    """Convert between currencies using live ECB exchange rates.

    Args:
        amount: The amount to convert
        from_currency: Source currency ISO 4217 code
        to_currency: Target currency ISO 4217 code

    Returns:
        Converted amount, exchange rate, rate date, and source
    """
    from_code = from_currency.upper()
    to_code = to_currency.upper()

    # Same-currency shortcut
    if from_code == to_code:
        return {
            "original_amount": amount,
            "from_currency": from_code,
            "converted_amount": amount,
            "to_currency": to_code,
            "exchange_rate": 1.0,
            "note": "Same currency, no conversion needed.",
        }

    try:
        from ....core.config import get_tools_config

        cfg = get_tools_config().utility.currency_converter
        base_url = getattr(cfg, "api_base_url", _DEFAULT_API_BASE_URL)
        timeout = getattr(cfg, "timeout_seconds", _DEFAULT_TIMEOUT)
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.get(
                f"{base_url}/latest",
                params={
                    "from": from_code,
                    "to": to_code,
                    "amount": amount,
                },
            )

        if response.status_code == 404:
            return {
                "error": (
                    f"Unsupported currency pair: {from_code} → {to_code}. "
                    f"Use standard ISO 4217 codes."
                ),
            }

        response.raise_for_status()
        data = response.json()

        rates = data.get("rates", {})
        rate_date = data.get("date", "")

        if to_code not in rates:
            return {
                "error": (f"Rate not found for {to_code}. Available: {list(rates.keys())}"),
            }

        converted = rates[to_code]
        rate = converted / amount if amount != 0 else 0

        logger.debug(
            "currency_conversion",
            amount=amount,
            from_currency=from_code,
            to_currency=to_code,
            rate=rate,
            date=rate_date,
        )

        return {
            "original_amount": amount,
            "from_currency": from_code,
            "converted_amount": round(converted, 2),
            "to_currency": to_code,
            "exchange_rate": round(rate, 6),
            "rate_date": rate_date,
            "source": "European Central Bank via Frankfurter API",
        }

    except httpx.TimeoutException:
        logger.warning("currency_api_timeout")
        return {
            "error": (
                "Currency conversion timed out. The Frankfurter API may be temporarily unavailable."
            ),
        }
    except httpx.HTTPStatusError as e:
        logger.warning(
            "currency_api_error",
            status=e.response.status_code,
            body=e.response.text[:200],
        )
        return {
            "error": (f"Currency API error ({e.response.status_code}): {e.response.text[:200]}"),
        }
    except Exception as e:
        logger.error("currency_conversion_error", error=str(e))
        return {"error": f"Currency conversion failed: {str(e)}"}


currency_converter_tool = StructuredTool.from_function(
    coroutine=_convert_currency,
    name="currency_converter",
    description=(
        "Convert between currencies using live exchange rates from the "
        "European Central Bank. WHEN TO USE: any question about currency "
        "conversion or exchange rates. Examples: 'convert 100 USD to EUR', "
        "'how much is 50 GBP in JPY', '1000 rupees to dollars'. "
        "Provide amount and ISO 4217 currency codes directly."
    ),
    args_schema=CurrencyConverterInput,
)
