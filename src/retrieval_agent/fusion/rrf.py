"""Reciprocal Rank Fusion (RRF) implementation.

RRF is a simple, effective method for combining ranked lists from
multiple retrieval systems. It was introduced by Cormack et al. (2009)
and has become a standard fusion technique.

The key insight is that RRF only uses rank positions, not raw scores,
making it robust to different scoring scales across systems.
"""

from collections import defaultdict

import structlog

from ..core.types import RetrievalResult

logger = structlog.get_logger()

# Minimum display score for visual clarity in normalized RRF results (0-1 range)
_MIN_DISPLAY_SCORE = 0.1


def reciprocal_rank_fusion(
    results_by_source: dict[str, list[RetrievalResult]],
    k: int = 60,
    top_k: int = 10,
) -> list[RetrievalResult]:
    """
    Combine results from multiple sources using Reciprocal Rank Fusion.

    RRF Score = Σ 1 / (k + rank_i) for each source i

    Properties of RRF:
    - Score normalization not needed (uses ranks, not scores)
    - Works well with heterogeneous systems (vector vs graph)
    - Single tunable parameter (k)
    - Proven effective in TREC experiments

    Args:
        results_by_source: Dict mapping source name to ranked results
        k: RRF constant (default 60, standard in literature)
            - Higher k reduces the impact of high ranks
            - Lower k emphasizes top-ranked results more
        top_k: Number of final results to return

    Returns:
        Fused and re-ranked list of RetrievalResult

    Example:
        >>> weaviate_results = [RetrievalResult(...), ...]
        >>> neo4j_results = [RetrievalResult(...), ...]
        >>> fused = reciprocal_rank_fusion({
        ...     "weaviate": weaviate_results,
        ...     "neo4j": neo4j_results,
        ... })
    """
    # Score accumulator by unique content key
    fused_scores: dict[str, float] = defaultdict(float)
    result_lookup: dict[str, RetrievalResult] = {}
    source_ranks: dict[str, dict[str, int]] = defaultdict(dict)

    for source, results in results_by_source.items():
        for rank, result in enumerate(results):
            # Create unique key for this result
            content_key = f"{result.source}:{result.id}"

            # RRF score contribution from this source
            # rank is 0-indexed, so we add 1 to get 1-indexed rank
            rrf_contribution = 1.0 / (k + rank + 1)
            fused_scores[content_key] += rrf_contribution

            # Track rank in each source for metadata
            source_ranks[content_key][source] = rank + 1

            # Keep the result with highest original score if duplicate
            if content_key not in result_lookup:
                result_lookup[content_key] = result
            elif result.score > result_lookup[content_key].score:
                result_lookup[content_key] = result

    # Sort by fused RRF score (descending)
    sorted_keys = sorted(
        fused_scores.keys(),
        key=lambda x: fused_scores[x],
        reverse=True,
    )

    # Normalize scores to 0-1 range for better UX
    # Max possible raw RRF score = num_sources / (k + 1) (if item is rank 1 in all sources)
    max_raw_score = max(fused_scores.values()) if fused_scores else 1.0
    min_raw_score = min(fused_scores.values()) if fused_scores else 0.0
    score_range = max_raw_score - min_raw_score if max_raw_score > min_raw_score else 1.0

    # Build final results with normalized RRF scores
    fused_results: list[RetrievalResult] = []

    for key in sorted_keys[:top_k]:
        original = result_lookup[key]
        raw_rrf_score = fused_scores[key]

        # Normalize to 0-1 range (best result = 1.0, worst in top_k = lower)
        normalized_score = (raw_rrf_score - min_raw_score) / score_range if score_range > 0 else 1.0
        # Ensure minimum score for visual clarity
        display_score = max(_MIN_DISPLAY_SCORE, normalized_score)

        # Create new result with normalized RRF score and fusion metadata
        fused_results.append(
            RetrievalResult(
                id=original.id,
                content=original.content,
                score=round(display_score, 3),  # Use normalized score
                source=original.source,
                metadata={
                    **original.metadata,
                    "original_score": original.score,
                    "raw_rrf_score": round(raw_rrf_score, 6),
                    "fusion_method": "rrf",
                    "rrf_k": k,
                    "source_ranks": source_ranks[key],
                },
            )
        )

    # Log fusion stats
    input_counts = {source: len(results) for source, results in results_by_source.items()}
    sources_used = list(results_by_source.keys())

    logger.info(
        "rrf_fusion_complete",
        sources=sources_used,
        input_counts=input_counts,
        output_count=len(fused_results),
        k=k,
    )

    return fused_results


def weighted_rrf(
    results_by_source: dict[str, list[RetrievalResult]],
    weights: dict[str, float],
    k: int = 60,
    top_k: int = 10,
) -> list[RetrievalResult]:
    """
    Weighted Reciprocal Rank Fusion.

    Extends RRF by allowing different weights for different sources.
    Useful when one source is known to be more reliable for certain queries.

    Args:
        results_by_source: Dict mapping source name to ranked results
        weights: Dict mapping source name to weight multiplier
        k: RRF constant
        top_k: Number of final results to return

    Returns:
        Fused and re-ranked list of RetrievalResult
    """
    fused_scores: dict[str, float] = defaultdict(float)
    result_lookup: dict[str, RetrievalResult] = {}

    for source, results in results_by_source.items():
        weight = weights.get(source, 1.0)

        for rank, result in enumerate(results):
            content_key = f"{result.source}:{result.id}"

            # Weighted RRF contribution
            rrf_contribution = weight / (k + rank + 1)
            fused_scores[content_key] += rrf_contribution

            if content_key not in result_lookup:
                result_lookup[content_key] = result

    sorted_keys = sorted(
        fused_scores.keys(),
        key=lambda x: fused_scores[x],
        reverse=True,
    )

    fused_results: list[RetrievalResult] = []

    for key in sorted_keys[:top_k]:
        original = result_lookup[key]
        fused_results.append(
            RetrievalResult(
                id=original.id,
                content=original.content,
                score=fused_scores[key],
                source=original.source,
                metadata={
                    **original.metadata,
                    "original_score": original.score,
                    "fusion_method": "weighted_rrf",
                },
            )
        )

    return fused_results
