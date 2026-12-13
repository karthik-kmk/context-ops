import asyncio
import os
import sys
from collections.abc import Sequence
from contextlib import AsyncExitStack

import structlog

from contextops.modules.documents.bge_embedding import (
    BGE_MODEL,
    BgeEmbedding,
    verify_bge_tokenizer,
)
from contextops.modules.documents.bge_tokenizer import BgeTokenizer
from contextops.modules.retrieval.application import (
    RetrieveKeywordEvidence,
    RetrieveVectorEvidence,
)
from contextops.modules.retrieval.hybrid import RetrieveKnowledge
from contextops.modules.retrieval.minilm import MiniLMReranker
from contextops.modules.retrieval.postgres import (
    PostgresEvidenceRevalidator,
    PostgresKeywordRepository,
    PostgresVectorRepository,
)
from contextops.modules.retrieval.reranking import (
    Reranker,
    RerankerUnavailable,
    RerankPassage,
)
from contextops.modules.retrieval.search import KnowledgeSearch
from contextops.shared.config import InteractiveSettings, Settings
from contextops.shared.database import UnitOfWork
from contextops.shared.embedding import (
    EmbeddingError,
    EmbeddingErrorCode,
    EmbeddingPort,
    EmbeddingVector,
)

log = structlog.get_logger(__name__)


class _UnavailableEmbedding:
    identity = BGE_MODEL

    async def embed_query(self, query: str) -> EmbeddingVector:
        raise EmbeddingError(EmbeddingErrorCode.MODEL_UNAVAILABLE)

    async def embed_documents(
        self, inputs: Sequence[str]
    ) -> tuple[EmbeddingVector, ...]:
        raise EmbeddingError(EmbeddingErrorCode.MODEL_UNAVAILABLE)


class _UnavailableReranker:
    async def score(
        self, query: str, passages: tuple[RerankPassage, ...]
    ) -> tuple[float, ...]:
        raise RerankerUnavailable("Local reranker is unavailable")


async def open_knowledge_search(
    settings: Settings | InteractiveSettings, uow: UnitOfWork, resources: AsyncExitStack
) -> KnowledgeSearch:
    root = settings.retrieval_bge_models_root
    if (
        root is None
        or sys.platform != "linux"
        or not os.statvfs(root).f_flag & os.ST_RDONLY
    ):
        raise RuntimeError("Retrieval requires a read-only BGE model mount")
    try:
        async with asyncio.timeout(settings.retrieval_warmup_timeout_seconds):
            tokenizer_path = root / "tokenizer.json"
            await asyncio.to_thread(verify_bge_tokenizer, tokenizer_path)
            tokenizer = await asyncio.to_thread(BgeTokenizer, tokenizer_path)
            bge = BgeEmbedding(root, tokenizer=tokenizer)
            resources.push_async_callback(bge.wait_idle)
            embedder: EmbeddingPort = bge
            try:
                await bge.embed_query("Local retrieval warm-up")
            except EmbeddingError as error:
                if error.code not in (
                    EmbeddingErrorCode.MODEL_UNAVAILABLE,
                    EmbeddingErrorCode.INFERENCE_FAILED,
                ):
                    raise
                log.warning("retrieval_vector_warmup_unavailable")
                embedder = _UnavailableEmbedding()
            reranker: Reranker | None = None
            if settings.retrieval_rerank_enabled:
                minilm_root = settings.retrieval_minilm_models_root
                if minilm_root is None:
                    raise RuntimeError("Missing reranker model directory")
                minilm = MiniLMReranker(minilm_root)
                resources.push_async_callback(minilm.wait_idle)
                reranker = minilm
                try:
                    await minilm.warm_up()
                except RerankerUnavailable:
                    log.warning("retrieval_reranker_warmup_unavailable")
                    reranker = _UnavailableReranker()
    except TimeoutError:
        raise RuntimeError("Retrieval warm-up deadline exceeded") from None
    except FileNotFoundError:
        raise RuntimeError("Required retrieval tokenizer is missing") from None

    evidence = PostgresEvidenceRevalidator(uow)
    retrieval = RetrieveKnowledge(
        RetrieveVectorEvidence(embedder, PostgresVectorRepository(uow)),
        RetrieveKeywordEvidence(PostgresKeywordRepository(uow)),
        evidence,
        reranker=reranker,
    )
    return KnowledgeSearch(
        retrieval,
        evidence,
        evidence,
        tokenizer,
        reranker_enabled=settings.retrieval_rerank_enabled,
    )
