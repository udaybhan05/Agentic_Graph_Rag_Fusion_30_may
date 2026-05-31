#!/usr/bin/env python3
"""Resolve a healthy local LRA base URL for CLI/Make targets."""

from __future__ import annotations

import os
import sys
import urllib.request


def _is_healthy(base_url: str, timeout_seconds: float = 1.5) -> bool:
    health_url = f"{base_url.rstrip('/')}/api/internal/health"
    request = urllib.request.Request(url=health_url, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            return response.status == 200
    except Exception:  # noqa: BLE001
        return False


def _build_candidates() -> list[str]:
    candidates: list[str] = []

    env_url = os.getenv("LRA_BASE_URL", "").strip()
    if env_url:
        candidates.append(env_url.rstrip("/"))

    for port_env in ("AGENT_PORT", "DOCKER_AGENT_PORT"):
        raw = os.getenv(port_env, "").strip()
        if raw.isdigit():
            candidates.append(f"http://localhost:{int(raw)}")

    candidates.extend(["http://localhost:8005", "http://localhost:8001"])

    unique_candidates: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        unique_candidates.append(candidate)

    return unique_candidates


def main() -> None:
    candidates = _build_candidates()

    for candidate in candidates:
        if _is_healthy(candidate):
            print(candidate)
            return

    # Fall back to first candidate so callers still get a deterministic URL.
    print(candidates[0] if candidates else "http://localhost:8005")
    sys.exit(0)


if __name__ == "__main__":
    main()
