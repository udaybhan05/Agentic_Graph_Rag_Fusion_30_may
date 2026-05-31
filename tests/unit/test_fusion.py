"""Unit tests for RRF fusion."""


from retrieval_agent.core.types import RetrievalResult
from retrieval_agent.fusion.rrf import reciprocal_rank_fusion, weighted_rrf


class TestReciprocalRankFusion:
    """Tests for the RRF fusion algorithm."""

    def test_single_source_preserves_order(self) -> None:
        """RRF with single source should preserve original ranking order."""
        results = [
            RetrievalResult(id="1", content="First", score=0.9, source="weaviate"),
            RetrievalResult(id="2", content="Second", score=0.8, source="weaviate"),
            RetrievalResult(id="3", content="Third", score=0.7, source="weaviate"),
        ]

        fused = reciprocal_rank_fusion({"weaviate": results})

        assert len(fused) == 3
        assert fused[0].id == "1"
        assert fused[1].id == "2"
        assert fused[2].id == "3"

    def test_multi_source_fusion_combines_scores(self) -> None:
        """RRF should combine scores from multiple sources."""
        weaviate_results = [
            RetrievalResult(id="w1", content="A", score=0.9, source="weaviate"),
            RetrievalResult(id="w2", content="B", score=0.8, source="weaviate"),
        ]
        neo4j_results = [
            RetrievalResult(id="n1", content="C", score=0.95, source="neo4j"),
            RetrievalResult(id="n2", content="D", score=0.7, source="neo4j"),
        ]

        fused = reciprocal_rank_fusion({
            "weaviate": weaviate_results,
            "neo4j": neo4j_results,
        })

        # Should have results from both sources
        assert len(fused) == 4
        source_ids = {r.id for r in fused}
        assert source_ids == {"w1", "w2", "n1", "n2"}

    def test_empty_sources_returns_empty(self) -> None:
        """RRF with no results should return empty list."""
        fused = reciprocal_rank_fusion({
            "weaviate": [],
            "neo4j": [],
        })

        assert fused == []

    def test_one_empty_source_still_works(self) -> None:
        """RRF should work when only one source has results."""
        results = [
            RetrievalResult(id="1", content="Only", score=0.9, source="weaviate"),
        ]

        fused = reciprocal_rank_fusion({
            "weaviate": results,
            "neo4j": [],
        })

        assert len(fused) == 1
        assert fused[0].id == "1"

    def test_top_k_limits_results(self) -> None:
        """RRF should respect top_k limit."""
        results = [
            RetrievalResult(id=str(i), content=f"Item {i}", score=1.0 - i * 0.1, source="weaviate")
            for i in range(10)
        ]

        fused = reciprocal_rank_fusion({"weaviate": results}, top_k=5)

        assert len(fused) == 5

    def test_k_parameter_affects_scoring(self) -> None:
        """Different k values should affect relative scoring (in raw RRF scores)."""
        results = [
            RetrievalResult(id="1", content="First", score=0.9, source="weaviate"),
            RetrievalResult(id="2", content="Second", score=0.8, source="weaviate"),
        ]

        # With low k, top rank gets much higher raw RRF score
        fused_low_k = reciprocal_rank_fusion({"weaviate": results}, k=1)
        raw_score_diff_low = (
            fused_low_k[0].metadata["raw_rrf_score"]
            - fused_low_k[1].metadata["raw_rrf_score"]
        )

        # With high k, raw RRF scores are more compressed
        fused_high_k = reciprocal_rank_fusion({"weaviate": results}, k=100)
        raw_score_diff_high = (
            fused_high_k[0].metadata["raw_rrf_score"]
            - fused_high_k[1].metadata["raw_rrf_score"]
        )

        # Raw RRF scores should show the k effect
        assert raw_score_diff_low > raw_score_diff_high

        # Display scores are normalized (best = 1.0)
        assert fused_low_k[0].score == 1.0
        assert fused_high_k[0].score == 1.0

    def test_metadata_includes_fusion_info(self) -> None:
        """Fused results should include fusion metadata."""
        results = [
            RetrievalResult(id="1", content="Test", score=0.9, source="weaviate"),
        ]

        fused = reciprocal_rank_fusion({"weaviate": results}, k=60)

        assert fused[0].metadata["fusion_method"] == "rrf"
        assert fused[0].metadata["rrf_k"] == 60
        assert fused[0].metadata["original_score"] == 0.9
        assert "source_ranks" in fused[0].metadata


class TestWeightedRRF:
    """Tests for weighted RRF variant."""

    def test_weights_affect_ranking(self) -> None:
        """Higher weighted source should contribute more to final score."""
        weaviate_results = [
            RetrievalResult(id="w1", content="W", score=0.9, source="weaviate"),
        ]
        neo4j_results = [
            RetrievalResult(id="n1", content="N", score=0.9, source="neo4j"),
        ]

        # Give neo4j higher weight
        fused = weighted_rrf(
            {"weaviate": weaviate_results, "neo4j": neo4j_results},
            weights={"weaviate": 1.0, "neo4j": 2.0},
        )

        # Neo4j result should rank higher due to weight
        assert fused[0].source == "neo4j"

    def test_missing_weight_defaults_to_one(self) -> None:
        """Sources without explicit weights should use 1.0."""
        results = [
            RetrievalResult(id="1", content="Test", score=0.9, source="weaviate"),
        ]

        # Don't provide weight for weaviate
        fused = weighted_rrf(
            {"weaviate": results},
            weights={},  # Empty weights
        )

        assert len(fused) == 1

