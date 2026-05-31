#!/usr/bin/env python3
"""Performance benchmark script for the retrieval agent.

Measures latency for:
- Parallel retrieval (Weaviate + Neo4j)
- RRF fusion
- LLM generation
- End-to-end query

Usage:
    # Against mock server
    uv run python scripts/benchmark.py

    # Against real knowledge base
    KNOWLEDGE_BASE__BASE_URL=http://localhost:8000 uv run python scripts/benchmark.py

    # With more iterations
    uv run python scripts/benchmark.py --iterations 20 --warmup 5
"""

import argparse
import asyncio
import statistics
import time
from dataclasses import dataclass

import httpx


@dataclass
class BenchmarkResult:
    """Results from a benchmark run."""

    name: str
    iterations: int
    min_ms: float
    max_ms: float
    mean_ms: float
    median_ms: float
    p95_ms: float
    p99_ms: float
    std_dev_ms: float


def calculate_percentile(data: list[float], percentile: float) -> float:
    """Calculate percentile value from sorted data."""
    if not data:
        return 0.0
    sorted_data = sorted(data)
    index = (len(sorted_data) - 1) * percentile / 100
    lower = int(index)
    upper = lower + 1
    if upper >= len(sorted_data):
        return sorted_data[-1]
    weight = index - lower
    return sorted_data[lower] * (1 - weight) + sorted_data[upper] * weight


def format_result(result: BenchmarkResult) -> str:
    """Format benchmark result for display."""
    return f"""
{result.name}
{'=' * len(result.name)}
  Iterations: {result.iterations}
  Min:        {result.min_ms:8.2f} ms
  Max:        {result.max_ms:8.2f} ms
  Mean:       {result.mean_ms:8.2f} ms
  Median:     {result.median_ms:8.2f} ms
  P95:        {result.p95_ms:8.2f} ms
  P99:        {result.p99_ms:8.2f} ms
  Std Dev:    {result.std_dev_ms:8.2f} ms
"""


async def benchmark_query(
    base_url: str,
    query: str,
    iterations: int,
    warmup: int,
) -> BenchmarkResult:
    """Benchmark the /api/internal/query endpoint."""
    latencies: list[float] = []

    async with httpx.AsyncClient(base_url=base_url, timeout=60.0) as client:
        # Warmup runs
        for _ in range(warmup):
            await client.post(
                "/api/internal/query",
                json={"query": query, "include_sources": False},
            )

        # Measured runs
        for i in range(iterations):
            start = time.perf_counter()
            response = await client.post(
                "/api/internal/query",
                json={"query": query, "include_sources": False},
            )
            latency_ms = (time.perf_counter() - start) * 1000
            latencies.append(latency_ms)

            if response.status_code != 200:
                print(f"  Warning: Request {i+1} failed with status {response.status_code}")

    return BenchmarkResult(
        name="Query Endpoint (Full Pipeline)",
        iterations=len(latencies),
        min_ms=min(latencies) if latencies else 0,
        max_ms=max(latencies) if latencies else 0,
        mean_ms=statistics.mean(latencies) if latencies else 0,
        median_ms=statistics.median(latencies) if latencies else 0,
        p95_ms=calculate_percentile(latencies, 95),
        p99_ms=calculate_percentile(latencies, 99),
        std_dev_ms=statistics.stdev(latencies) if len(latencies) > 1 else 0,
    )


async def benchmark_health(
    base_url: str,
    iterations: int,
) -> BenchmarkResult:
    """Benchmark the /api/internal/health endpoint."""
    latencies: list[float] = []

    async with httpx.AsyncClient(base_url=base_url, timeout=30.0) as client:
        for _ in range(iterations):
            start = time.perf_counter()
            await client.get("/api/internal/health")
            latency_ms = (time.perf_counter() - start) * 1000
            latencies.append(latency_ms)

    return BenchmarkResult(
        name="Health Endpoint",
        iterations=len(latencies),
        min_ms=min(latencies) if latencies else 0,
        max_ms=max(latencies) if latencies else 0,
        mean_ms=statistics.mean(latencies) if latencies else 0,
        median_ms=statistics.median(latencies) if latencies else 0,
        p95_ms=calculate_percentile(latencies, 95),
        p99_ms=calculate_percentile(latencies, 99),
        std_dev_ms=statistics.stdev(latencies) if len(latencies) > 1 else 0,
    )


async def benchmark_concurrent(
    base_url: str,
    query: str,
    concurrent_requests: int,
    iterations: int,
) -> BenchmarkResult:
    """Benchmark concurrent requests."""
    latencies: list[float] = []

    async with httpx.AsyncClient(base_url=base_url, timeout=60.0) as client:
        for i in range(iterations):
            tasks = [
                client.post(
                    "/api/internal/query",
                    json={"query": query, "include_sources": False},
                )
                for _ in range(concurrent_requests)
            ]

            try:
                start = time.perf_counter()
                await asyncio.gather(*tasks)
                latency_ms = (time.perf_counter() - start) * 1000
                latencies.append(latency_ms)
            except httpx.RemoteProtocolError as e:
                print(f"  Warning: Concurrent request {i + 1} failed: {e}")
                continue

    return BenchmarkResult(
        name=f"Concurrent Requests ({concurrent_requests} parallel)",
        iterations=len(latencies),
        min_ms=min(latencies) if latencies else 0,
        max_ms=max(latencies) if latencies else 0,
        mean_ms=statistics.mean(latencies) if latencies else 0,
        median_ms=statistics.median(latencies) if latencies else 0,
        p95_ms=calculate_percentile(latencies, 95),
        p99_ms=calculate_percentile(latencies, 99),
        std_dev_ms=statistics.stdev(latencies) if len(latencies) > 1 else 0,
    )


async def benchmark_streaming(
    base_url: str,
    query: str,
    iterations: int,
) -> tuple[BenchmarkResult, BenchmarkResult]:
    """Benchmark streaming endpoint - time to first token and total time.

    NOTE: Streaming is via the AG-UI protocol at POST /copilot.
    This benchmark sends a minimal AG-UI RunAgentInput payload.
    """
    ttft_latencies: list[float] = []  # Time to first token
    total_latencies: list[float] = []

    agui_payload = {
        "thread_id": "benchmark-thread",
        "run_id": "benchmark-run",
        "messages": [{"id": "bench-msg", "role": "user", "content": query}],
        "tools": [],
        "context": [],
    }

    async with httpx.AsyncClient(base_url=base_url, timeout=60.0) as client:
        for i in range(iterations):
            start = time.perf_counter()
            first_token_time: float | None = None

            try:
                async with client.stream(
                    "POST",
                    "/copilot",
                    json=agui_payload,
                ) as response:
                    async for line in response.aiter_lines():
                        if first_token_time is None and "token" in line:
                            first_token_time = (time.perf_counter() - start) * 1000

                total_ms = (time.perf_counter() - start) * 1000
                total_latencies.append(total_ms)

                if first_token_time is not None:
                    ttft_latencies.append(first_token_time)
            except httpx.RemoteProtocolError as e:
                print(f"  Warning: Streaming request {i + 1} failed: {e}")
                continue

    ttft_result = BenchmarkResult(
        name="Streaming - Time to First Token",
        iterations=len(ttft_latencies),
        min_ms=min(ttft_latencies) if ttft_latencies else 0,
        max_ms=max(ttft_latencies) if ttft_latencies else 0,
        mean_ms=statistics.mean(ttft_latencies) if ttft_latencies else 0,
        median_ms=statistics.median(ttft_latencies) if ttft_latencies else 0,
        p95_ms=calculate_percentile(ttft_latencies, 95),
        p99_ms=calculate_percentile(ttft_latencies, 99),
        std_dev_ms=statistics.stdev(ttft_latencies) if len(ttft_latencies) > 1 else 0,
    )

    total_result = BenchmarkResult(
        name="Streaming - Total Time",
        iterations=len(total_latencies),
        min_ms=min(total_latencies) if total_latencies else 0,
        max_ms=max(total_latencies) if total_latencies else 0,
        mean_ms=statistics.mean(total_latencies) if total_latencies else 0,
        median_ms=statistics.median(total_latencies) if total_latencies else 0,
        p95_ms=calculate_percentile(total_latencies, 95),
        p99_ms=calculate_percentile(total_latencies, 99),
        std_dev_ms=statistics.stdev(total_latencies) if len(total_latencies) > 1 else 0,
    )

    return ttft_result, total_result


async def run_benchmarks(args: argparse.Namespace) -> None:
    """Run all benchmarks."""
    base_url = args.base_url.rstrip("/")
    query = args.query

    print(f"\n{'=' * 60}")
    print("Retrieval Agent Performance Benchmark")
    print(f"{'=' * 60}")
    print(f"Target:      {base_url}")
    print(f"Iterations:  {args.iterations}")
    print(f"Warmup:      {args.warmup}")
    print(f"Query:       {query[:50]}...")
    print(f"{'=' * 60}\n")

    # Health check first
    print("Running benchmarks...\n")

    # 1. Health endpoint
    health_result = await benchmark_health(base_url, args.iterations)
    print(format_result(health_result))

    # 2. Query endpoint
    query_result = await benchmark_query(base_url, query, args.iterations, args.warmup)
    print(format_result(query_result))

    # 3. Streaming endpoint
    ttft_result, stream_total_result = await benchmark_streaming(
        base_url, query, args.iterations
    )
    print(format_result(ttft_result))
    print(format_result(stream_total_result))

    # 4. Concurrent requests
    if args.concurrent > 1:
        concurrent_result = await benchmark_concurrent(
            base_url, query, args.concurrent, args.iterations
        )
        print(format_result(concurrent_result))

    # Summary
    print(f"\n{'=' * 60}")
    print("Summary")
    print(f"{'=' * 60}")
    print(f"Health check:          {health_result.median_ms:8.2f} ms (median)")
    print(f"Full query:            {query_result.median_ms:8.2f} ms (median)")
    print(f"Streaming TTFT:        {ttft_result.median_ms:8.2f} ms (median)")
    print(f"Streaming total:       {stream_total_result.median_ms:8.2f} ms (median)")
    if args.concurrent > 1:
        print(
            f"Concurrent ({args.concurrent}x):       {concurrent_result.median_ms:8.2f} ms (median)"
        )
    print(f"{'=' * 60}\n")


def main() -> None:
    """Entry point for benchmark CLI."""
    parser = argparse.ArgumentParser(description="Benchmark the retrieval agent")
    parser.add_argument(
        "--base-url",
        default="http://localhost:8005",
        help="Base URL of the retrieval agent",
    )
    parser.add_argument(
        "--iterations",
        type=int,
        default=10,
        help="Number of iterations per benchmark",
    )
    parser.add_argument(
        "--warmup",
        type=int,
        default=3,
        help="Number of warmup iterations",
    )
    parser.add_argument(
        "--concurrent",
        type=int,
        default=5,
        help="Number of concurrent requests for concurrency test",
    )
    parser.add_argument(
        "--query",
        default="What are the billing plans available for consulting services?",
        help="Query to use for benchmarking",
    )

    args = parser.parse_args()
    asyncio.run(run_benchmarks(args))


if __name__ == "__main__":
    main()
