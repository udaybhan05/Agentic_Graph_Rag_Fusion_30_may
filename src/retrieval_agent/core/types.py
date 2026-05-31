"""Core type definitions for the retrieval agent."""

from dataclasses import dataclass, field
from typing import Any, TypeIs


@dataclass(frozen=True, slots=True)
class Success[T]:
    """Successful result container."""

    value: T

    def is_success(self) -> bool:
        """Check if this is a success result."""
        return True

    def is_failure(self) -> bool:
        """Check if this is a failure result."""
        return False


@dataclass(frozen=True, slots=True)
class Failure[E]:
    """Failure result container."""

    error: E

    def is_success(self) -> bool:
        """Check if this is a success result."""
        return False

    def is_failure(self) -> bool:
        """Check if this is a failure result."""
        return True


# Type alias for Result
type Result[T, E] = Success[T] | Failure[E]


def is_success[T, E](result: Success[T] | Failure[E]) -> TypeIs[Success[T]]:
    """TypeIs guard that narrows Result in both branches."""
    return isinstance(result, Success)


def is_failure[T, E](result: Success[T] | Failure[E]) -> TypeIs[Failure[E]]:
    """TypeIs guard that narrows Result in both branches."""
    return isinstance(result, Failure)


def success[T](value: T) -> Success[T]:
    """Create a success result."""
    return Success(value)


def failure[E](error: E) -> Failure[E]:
    """Create a failure result."""
    return Failure(error)


@dataclass
class RetrievalResult:
    """
    Single retrieved item with metadata.

    Represents a chunk from Weaviate or a node from Neo4j,
    normalized to a common format for fusion.
    """

    id: str
    content: str
    score: float
    source: str  # "weaviate" or "neo4j"
    metadata: dict[str, Any] = field(default_factory=dict)
    rerank_score: float | None = None  # Score from cross-encoder reranking (if applied)

    @property
    def confidence_score(self) -> float | None:
        """Extract confidence_score from metadata if present and valid.

        Checks raw_columns (graph path) first, then top-level metadata
        (vector path). Returns None when absent or out of range.
        """
        raw = self.metadata.get("raw_columns", {})
        cs = raw.get("confidence_score") if isinstance(raw, dict) else None
        if cs is None:
            cs = self.metadata.get("confidence_score")
        if isinstance(cs, (int, float)) and 0.0 <= float(cs) <= 1.0:
            return float(cs)
        return None

    @property
    def effective_score(self) -> float:
        """Return rerank_score if available, otherwise original score."""
        return self.rerank_score if self.rerank_score is not None else self.score

    def to_context_string(self) -> str:
        """Format for LLM context inclusion."""
        return f"[{self.source}:{self.id}] {self.content}"


@dataclass
class GenerationResult:
    """
    LLM generation result with metadata.

    Contains the generated answer along with provenance
    and performance information.
    """

    answer: str
    sources_used: list[str]
    tokens_used: int
    latency_ms: float
