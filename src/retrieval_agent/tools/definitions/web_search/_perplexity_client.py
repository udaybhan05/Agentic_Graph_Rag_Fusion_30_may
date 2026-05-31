"""Shared Perplexity API client singleton.

All Perplexity tools share this client for connection pooling and
consistent error handling. Uses the Perplexity Sonar API endpoint
at ``https://api.perplexity.ai/v1/sonar``.
"""

import json as _json
import re
import threading
from collections.abc import Awaitable, Callable
from typing import Any, Literal

import httpx
import structlog

logger = structlog.get_logger()

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)

_client_lock = threading.Lock()
_client_instance: "PerplexityClient | None" = None


class PerplexityClient:
    """Async HTTP client for the Perplexity Sonar API.

    Parameters
    ----------
    api_key:
        Perplexity API Bearer token.
    base_url:
        API base URL (default ``https://api.perplexity.ai``).
    max_connections:
        Connection pool size (default 20).
    keepalive_expiry:
        Idle connection TTL in seconds (default 30).
    """

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = "https://api.perplexity.ai",
        max_connections: int = 20,
        keepalive_expiry: int = 30,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._http = httpx.AsyncClient(
            base_url=self._base_url,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            limits=httpx.Limits(
                max_connections=max_connections,
                max_keepalive_connections=max_connections,
                keepalive_expiry=keepalive_expiry,
            ),
        )

    async def complete(
        self,
        model: str,
        query: str,
        *,
        system_prompt: str = "Be precise and concise.",
        timeout: float | None = None,
        search_context_size: str = "medium",
        endpoint: str = "/v1/sonar",
        search_type: str | None = None,
    ) -> dict[str, Any] | str:
        """Send a chat completion request to the Perplexity API.

        Returns a dict with ``answer``, ``citations``, ``search_results``,
        and ``usage`` on success, or an error string on failure.
        """
        web_search_options: dict[str, Any] = {"search_context_size": search_context_size}
        if search_type:
            web_search_options["search_type"] = search_type

        payload: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": query},
            ],
            "web_search_options": web_search_options,
        }

        try:
            response = await self._http.post(
                endpoint,
                json=payload,
                timeout=timeout,
            )
        except httpx.TimeoutException:
            logger.warning("perplexity_timeout", model=model, timeout=timeout)
            return f"Request timed out after {timeout}s. The query may be too complex for this tool's time limit."
        except httpx.HTTPError as exc:
            logger.error("perplexity_http_error", model=model, error=str(exc))
            return f"Service unavailable: {exc}"

        if response.status_code == 401:
            logger.error("perplexity_auth_failed", model=model)
            return "Authentication failed. The Perplexity API key may be invalid or expired."

        if response.status_code == 429:
            logger.warning("perplexity_rate_limited", model=model)
            return "Rate limited by Perplexity API. Please try again shortly."

        if response.status_code >= 500:
            logger.error("perplexity_server_error", model=model, status=response.status_code)
            return f"Service unavailable (HTTP {response.status_code}). Please try again later."

        if response.status_code != 200:
            logger.error("perplexity_unexpected_status", model=model, status=response.status_code)
            return f"Unexpected error (HTTP {response.status_code})."

        try:
            data = response.json()
        except Exception:
            logger.error("perplexity_invalid_json", model=model)
            return "Failed to parse API response."

        return self._parse_response(data)

    async def complete_stream(
        self,
        model: str,
        query: str,
        *,
        system_prompt: str = "Be precise and concise.",
        timeout: float | None = None,
        search_context_size: str = "medium",
        endpoint: str = "/v1/sonar",
        search_type: str | None = None,
        stream_mode: Literal["full", "concise"] = "full",
        on_reasoning_step: Callable[[str, list[str]], Awaitable[None]] | None = None,
    ) -> dict[str, Any] | str:
        """Stream a chat completion from the Perplexity API.

        Identical contract to :meth:`complete` but sends ``stream: true`` so
        the HTTP connection stays alive while the model works.  Required for
        long-running models like ``sonar-deep-research``.

        When *stream_mode* is ``"concise"`` the API emits separate
        ``chat.reasoning`` events with intermediate search progress
        (thoughts, search keywords).  If *on_reasoning_step* is provided
        it is called for each reasoning step so callers can surface
        real-time progress to the frontend.
        """
        web_search_options: dict[str, Any] = {"search_context_size": search_context_size}
        if search_type:
            web_search_options["search_type"] = search_type

        payload: dict[str, Any] = {
            "model": model,
            "stream": True,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": query},
            ],
            "web_search_options": web_search_options,
        }
        if stream_mode != "full":
            payload["stream_mode"] = stream_mode

        try:
            async with self._http.stream(
                "POST",
                endpoint,
                json=payload,
                timeout=httpx.Timeout(timeout, connect=10.0) if timeout else None,
            ) as response:
                if response.status_code == 401:
                    logger.error("perplexity_auth_failed", model=model)
                    return (
                        "Authentication failed. The Perplexity API key may be invalid or expired."
                    )
                if response.status_code == 429:
                    logger.warning("perplexity_rate_limited", model=model)
                    return "Rate limited by Perplexity API. Please try again shortly."
                if response.status_code >= 500:
                    logger.error(
                        "perplexity_server_error", model=model, status=response.status_code
                    )
                    return f"Service unavailable (HTTP {response.status_code}). Please try again later."
                if response.status_code != 200:
                    logger.error(
                        "perplexity_unexpected_status", model=model, status=response.status_code
                    )
                    return f"Unexpected error (HTTP {response.status_code})."

                content_chunks: list[str] = []
                citations: list[str] = []
                search_results: list[dict[str, Any]] = []
                usage: dict[str, Any] = {}

                async for raw_line in response.aiter_lines():
                    line = raw_line.strip()
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[len("data:") :].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk = _json.loads(data_str)
                    except _json.JSONDecodeError:
                        continue

                    chunk_object = chunk.get("object", "")

                    # Intermediate reasoning events (concise mode,
                    # primarily sonar-deep-research multi-step)
                    if on_reasoning_step and chunk_object == "chat.reasoning":
                        choices = chunk.get("choices", [])
                        if choices:
                            delta = choices[0].get("delta", {})
                            for step in delta.get("reasoning_steps", []):
                                thought = step.get("thought", "")
                                keywords = step.get("web_search", {}).get("search_keywords", [])
                                if thought or keywords:
                                    try:
                                        await on_reasoning_step(thought, keywords)
                                    except Exception:  # noqa: BLE001
                                        logger.debug(
                                            "perplexity_reasoning_callback_error",
                                            exc_info=True,
                                        )
                        continue

                    # Reasoning-done fires once after all searches
                    # complete — emit a progress signal with source count
                    if on_reasoning_step and chunk_object == "chat.reasoning.done":
                        sr = chunk.get("search_results", [])
                        try:
                            await on_reasoning_step(
                                f"Found {len(sr)} sources, generating answer...",
                                [],
                            )
                        except Exception:  # noqa: BLE001
                            logger.debug(
                                "perplexity_reasoning_callback_error",
                                exc_info=True,
                            )
                        if sr:
                            search_results = sr
                        continue

                    # Accumulate content deltas
                    choices = chunk.get("choices", [])
                    if choices:
                        delta = choices[0].get("delta", {})
                        if delta.get("content"):
                            content_chunks.append(delta["content"])

                    # Citations and search_results appear on chunks
                    if chunk.get("citations"):
                        citations = chunk["citations"]
                    if chunk.get("search_results"):
                        search_results = chunk["search_results"]
                    if chunk.get("usage"):
                        usage = chunk["usage"]

        except httpx.TimeoutException:
            logger.warning("perplexity_stream_timeout", model=model, timeout=timeout)
            return f"Request timed out after {timeout}s. The query may be too complex for this tool's time limit."
        except httpx.HTTPError as exc:
            logger.error("perplexity_stream_http_error", model=model, error=str(exc))
            return f"Service unavailable: {exc}"

        raw_answer = "".join(content_chunks)
        answer = _THINK_RE.sub("", raw_answer).strip()

        return {
            "answer": answer,
            "citations": citations,
            "search_results": search_results,
            "usage": usage,
        }

    @staticmethod
    def _parse_response(data: dict[str, Any]) -> dict[str, Any]:
        """Extract answer, citations, search_results, and usage from the API response."""
        choices = data.get("choices", [])
        raw_answer = ""
        if choices:
            msg = choices[0].get("message", {})
            raw_answer = msg.get("content", "") if isinstance(msg, dict) else ""

        # Strip <think>...</think> blocks from reasoning models
        answer = _THINK_RE.sub("", raw_answer).strip()

        citations = data.get("citations", [])
        search_results = data.get("search_results", [])
        usage = data.get("usage", {})

        return {
            "answer": answer,
            "citations": citations,
            "search_results": search_results,
            "usage": usage,
        }


def format_perplexity_output(result: dict[str, Any]) -> str:
    """Format Perplexity API result as answer text with source URLs."""
    answer = str(result.get("answer", ""))
    citations = list(result.get("citations", []) or [])

    if not citations:
        return answer

    sources = "\n".join(f"[{i + 1}] {url}" for i, url in enumerate(citations))
    return f"{answer}\n\nSources:\n{sources}"


def get_perplexity_client(api_key: str) -> PerplexityClient:
    """Return a singleton ``PerplexityClient`` instance.

    Thread-safe via double-checked locking. The same instance is reused
    across all Perplexity tool invocations for connection pooling.
    """
    global _client_instance  # noqa: PLW0603

    if _client_instance is not None:
        if api_key != _client_instance._api_key:
            logger.warning(
                "perplexity_client_key_mismatch",
                hint="Singleton was created with a different API key. All tools share one client.",
            )
        return _client_instance

    with _client_lock:
        if _client_instance is not None:
            return _client_instance
        _client_instance = PerplexityClient(api_key)
        logger.info("perplexity_client_initialized")
        return _client_instance
