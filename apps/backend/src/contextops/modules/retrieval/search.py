import asyncio

from contextops.modules.documents.bge_embedding import BGE_MODEL, QUERY_INSTRUCTION
from contextops.shared.database import AuthorizationContext

from .domain import HybridQuery, InvalidQuery
from .evidence import (
    AssembleEvidence,
    EvidenceLimits,
    EvidenceResult,
    EvidenceTokenizer,
    NeighborRepository,
)
from .hybrid import EvidenceRevalidator, RetrieveKnowledge


class KnowledgeSearch:
    def __init__(
        self,
        retrieve: RetrieveKnowledge,
        neighbors: NeighborRepository,
        revalidator: EvidenceRevalidator,
        tokenizer: EvidenceTokenizer,
        *,
        reranker_enabled: bool,
    ) -> None:
        self._retrieve = retrieve
        self._neighbors = neighbors
        self._revalidator = revalidator
        self._tokenizer = tokenizer
        self._reranker_enabled = reranker_enabled

    def _validate_tokens(self, query: str) -> None:
        if (
            self._tokenizer.count(QUERY_INSTRUCTION + query, special_tokens=True)
            > BGE_MODEL.max_input_tokens
        ):
            raise InvalidQuery("Query exceeds the embedding token limit")
        # Both pinned models use the same tokenizer. MiniLM reserves three
        # special tokens and at least one passage token in its 512-token pair.
        if self._reranker_enabled and self._tokenizer.count(query) > 508:
            raise InvalidQuery("Query exceeds the reranker token limit")

    async def validate_tokens(self, query: str) -> None:
        await asyncio.to_thread(self._validate_tokens, query)

    async def execute(
        self, query: HybridQuery, context: AuthorizationContext, *, top_k: int
    ) -> EvidenceResult:
        limits = EvidenceLimits(anchors=min(top_k, max(5, top_k - 3)), chunks=top_k)
        await self.validate_tokens(query.text)
        ranked = await self._retrieve.execute(query, context)
        return await AssembleEvidence(
            self._neighbors, self._revalidator, self._tokenizer, limits
        ).execute(query, ranked, context)
