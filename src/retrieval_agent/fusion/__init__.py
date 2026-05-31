"""Result fusion strategies for combining multi-source retrieval."""

from .rrf import reciprocal_rank_fusion

__all__ = [
    "reciprocal_rank_fusion",
]
