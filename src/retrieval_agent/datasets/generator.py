"""Synthetic Q&A dataset generator using RAGAS TestsetGenerator."""

import os
from pathlib import Path

import litellm
import structlog

from retrieval_agent.datasets.data_model import DatasetGenerationConfig, SilverSample
from retrieval_agent.datasets.storage import write_samples_jsonl

logger = structlog.get_logger()


class LiteLLMEmbeddings:
    """LangChain-compatible embeddings using LiteLLM.

    Provides a unified interface for embeddings that works with any
    LiteLLM-supported provider (Vertex AI, OpenAI, Gemini, etc.).
    """

    def __init__(
        self,
        model: str = "vertex_ai/gemini-embedding-001",
        dimensions: int | None = 1536,
    ):
        """Initialize with embedding model.

        Args:
            model: LiteLLM embedding model identifier.
            dimensions: Output embedding dimensions (default: 1536).
        """
        self.model = model
        self.dimensions = dimensions

    def _get_kwargs(self, texts: list[str]) -> dict:
        """Build kwargs for embedding call."""
        kwargs: dict = {"model": self.model, "input": texts}
        if self.dimensions:
            kwargs["dimensions"] = self.dimensions
        return kwargs

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Embed a list of documents.

        Args:
            texts: List of text strings to embed.

        Returns:
            List of embedding vectors.
        """
        kwargs = self._get_kwargs(texts)
        response = litellm.embedding(**kwargs)
        return [item["embedding"] for item in response.data]

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        """Async embed a list of documents.

        Args:
            texts: List of text strings to embed.

        Returns:
            List of embedding vectors.
        """
        kwargs = self._get_kwargs(texts)
        response = await litellm.aembedding(**kwargs)
        return [item["embedding"] for item in response.data]

    def embed_query(self, text: str) -> list[float]:
        """Embed a single query text.

        Args:
            text: Text string to embed.

        Returns:
            Embedding vector.
        """
        kwargs = self._get_kwargs([text])
        response = litellm.embedding(**kwargs)
        return response.data[0]["embedding"]

    async def aembed_query(self, text: str) -> list[float]:
        """Async embed a single query text.

        Args:
            text: Text string to embed.

        Returns:
            Embedding vector.
        """
        kwargs = self._get_kwargs([text])
        response = await litellm.aembedding(**kwargs)
        return response.data[0]["embedding"]


class SyntheticGenerator:
    """Generate synthetic Q&A pairs using RAGAS TestsetGenerator.

    Produces question-answer pairs from knowledge base documents
    for creating evaluation datasets.
    """

    def __init__(self, config: DatasetGenerationConfig):
        """Initialize generator.

        Args:
            config: Generation configuration (model, target count, paths).
        """
        self.config = config
        self._generator = None
        self._llm = None
        self._embeddings = None

    def _get_generator(self):
        """Lazy initialization of RAGAS TestsetGenerator."""
        if self._generator is None:
            from langchain_litellm import ChatLiteLLM
            from ragas.embeddings import LangchainEmbeddingsWrapper
            from ragas.llms import LangchainLLMWrapper
            from ragas.testset import TestsetGenerator

            # Get embedding model from env var or use default
            embedding_model = os.environ.get(
                "EMBEDDING_MODEL_EVALUATION", "vertex_ai/gemini-embedding-001"
            )
            embedding_dimensions = int(os.environ.get("EMBEDDING_DIMENSIONS_EVALUATION", "1536"))

            # Create LLM and embeddings using LiteLLM (unified provider support)
            llm = ChatLiteLLM(model=self.config.model, temperature=0.7)
            embeddings = LiteLLMEmbeddings(
                model=embedding_model,
                dimensions=embedding_dimensions,
            )

            self._llm = LangchainLLMWrapper(llm)
            self._embeddings = LangchainEmbeddingsWrapper(embeddings)

            logger.info(
                "generator_initialized",
                llm_model=self.config.model,
                embedding_model=embedding_model,
            )

            # Create generator
            self._generator = TestsetGenerator(
                llm=self._llm,
                embedding_model=self._embeddings,
            )

        return self._generator

    def _load_documents(self) -> list:
        """Load documents from the configured path.

        Returns:
            List of LangChain Document objects.
        """
        from langchain_community.document_loaders import DirectoryLoader, TextLoader

        docs_path = Path(self.config.documents_path)

        if not docs_path.exists():
            raise FileNotFoundError(f"Documents path not found: {docs_path}")

        if docs_path.is_file():
            # Single file
            loader = TextLoader(str(docs_path))
            return loader.load()

        # Directory - load all text files
        loader = DirectoryLoader(
            str(docs_path),
            glob="**/*.md",  # Markdown files
            loader_cls=TextLoader,
            show_progress=True,
        )
        docs = loader.load()

        # Also load .txt files
        txt_loader = DirectoryLoader(
            str(docs_path),
            glob="**/*.txt",
            loader_cls=TextLoader,
            show_progress=True,
        )
        docs.extend(txt_loader.load())

        logger.info(
            "documents_loaded",
            path=str(docs_path),
            count=len(docs),
        )

        return docs

    async def generate(self) -> list[SilverSample]:
        """Generate synthetic samples from documents.

        Process:
            1. Load documents from config.documents_path
            2. Initialize RAGAS TestsetGenerator
            3. Generate testset with target size
            4. Convert to SilverSample objects
            5. Save to config.output_path

        Returns:
            List of generated SilverSample objects.

        Note:
            Uses default_query_distribution for variety:
            - 50% SingleHopSpecific (simple factual)
            - 25% MultiHopAbstract (reasoning)
            - 25% MultiHopSpecific (multi-hop)
        """
        # Load documents
        documents = self._load_documents()

        if not documents:
            logger.warning("no_documents_found", path=self.config.documents_path)
            return []

        # Generate samples
        samples = await self.generate_from_documents(
            documents, target_count=self.config.target_samples
        )

        # Save to output path
        if samples:
            output_path = Path(self.config.output_path)
            count = write_samples_jsonl(samples, output_path)
            logger.info(
                "samples_saved",
                path=str(output_path),
                count=count,
            )

        return samples

    async def generate_from_documents(
        self,
        documents: list,
        target_count: int = 200,
    ) -> list[SilverSample]:
        """Generate from pre-loaded documents.

        Args:
            documents: LangChain Document objects.
            target_count: Target number of samples to generate.

        Returns:
            List of generated SilverSample objects.
        """
        generator = self._get_generator()

        logger.info(
            "generation_starting",
            document_count=len(documents),
            target_count=target_count,
        )

        try:
            # Generate testset using langchain docs method
            # This handles KnowledgeGraph creation internally
            testset = generator.generate_with_langchain_docs(
                documents,
                testset_size=target_count,
            )

            # Convert to pandas for processing
            df = testset.to_pandas()

            logger.info(
                "testset_generated",
                rows=len(df),
                columns=list(df.columns),
            )

            # Convert to SilverSample objects
            samples = []
            for _, row in df.iterrows():
                # Map RAGAS synthesizer names to difficulty
                synthesizer = row.get("synthesizer_name", "")
                if "SingleHop" in synthesizer:
                    difficulty = "simple"
                elif "MultiHopAbstract" in synthesizer:
                    difficulty = "medium"
                else:
                    difficulty = "complex"

                # Extract context references
                contexts = row.get("retrieved_contexts", [])
                if isinstance(contexts, str):
                    contexts = [contexts]

                sample = SilverSample(
                    question=str(row.get("user_input", "")),
                    expected_answer=str(row.get("reference", "")),
                    context_references=contexts,
                    difficulty=difficulty,
                    synthesizer_name=synthesizer,
                )
                samples.append(sample)

            logger.info(
                "generation_complete",
                total_samples=len(samples),
                simple=sum(1 for s in samples if s.difficulty == "simple"),
                medium=sum(1 for s in samples if s.difficulty == "medium"),
                complex=sum(1 for s in samples if s.difficulty == "complex"),
            )

            return samples

        except Exception as e:
            logger.error("generation_failed", error=str(e))
            raise
