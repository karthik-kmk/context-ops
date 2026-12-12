import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from math import hypot, isclose, isfinite
from typing import Protocol
from uuid import UUID

import structlog

from contextops.shared.embedding import (
    EmbeddingError,
    EmbeddingErrorCode,
    EmbeddingModel,
    EmbeddingPort,
    EmbeddingVector,
)
from contextops.shared.jobs.application import (
    Failure,
    IngestionClaim,
    IngestionJobs,
    maintain_ingestion_lease,
)

from .chunking import Chunk, ChunkingError, DocumentChunker
from .parsed_document import ParserUnavailable
from .ports import DocumentParserPort
from .storage import PdfErrorCode, PdfValidationError, StoredSource

INGESTION_BATCH_SIZE = 8
PARSER_VERSION = "docling-slim-2.157.0"
CHUNKING_VERSION = "structure-v1-384-48"
logger = structlog.get_logger(__name__)


@dataclass(frozen=True, slots=True)
class IngestionSource:
    tenant_id: UUID
    owner_id: UUID
    document_id: UUID
    storage_key: str
    stored: StoredSource


@dataclass(frozen=True, slots=True)
class StagedChunk:
    chunk: Chunk
    vector: EmbeddingVector


class ActivationState(StrEnum):
    COMMITTED = "committed"
    RUNNING = "running"
    LOST = "lost"


class ActivationUncertain(RuntimeError):
    pass


class IngestionIndex(Protocol):
    async def prepare(self, claim: IngestionClaim) -> IngestionSource | None: ...
    async def stage(
        self, claim: IngestionClaim, chunks: Sequence[StagedChunk]
    ) -> bool: ...
    async def activate(
        self,
        claim: IngestionClaim,
        page_count: int,
        chunk_count: int,
        model: EmbeddingModel,
    ) -> bool: ...
    async def reconcile(
        self, claim: IngestionClaim, source: IngestionSource
    ) -> ActivationState: ...


class IngestDocument:
    def __init__(
        self,
        jobs: IngestionJobs,
        index: IngestionIndex,
        parser: DocumentParserPort,
        chunker: DocumentChunker,
        embedder: EmbeddingPort,
    ) -> None:
        self._jobs = jobs
        self._index = index
        self._parser = parser
        self._chunker = chunker
        self._embedder = embedder

    async def run(self, job_id: UUID) -> bool:
        claim = await self._jobs.claim(job_id)
        if claim is None:
            return False
        stop = asyncio.Event()
        pulse = asyncio.create_task(maintain_ingestion_lease(self._jobs, claim, stop))
        work = asyncio.create_task(self._process(claim))
        try:
            done, _ = await asyncio.wait(
                (work, pulse), return_when=asyncio.FIRST_COMPLETED
            )
            if work in done:
                return work.result()
            # A failed heartbeat or database check fences all subsequent work.
            return False
        finally:
            stop.set()
            work.cancel()
            pulse.cancel()
            await asyncio.gather(work, pulse, return_exceptions=True)

    async def _process(self, claim: IngestionClaim) -> bool:
        log = logger.bind(
            job_id=str(claim.job_id), correlation_id=str(claim.correlation_id)
        )
        try:
            source = await self._index.prepare(claim)
            if source is None:
                return False
            document = await self._parser.parse(
                source.storage_key, expected_source=source.stored
            )
            chunks = await asyncio.to_thread(self._chunker.chunk, document)
            if not chunks:
                raise PdfValidationError(PdfErrorCode.NO_TEXT)
            for start in range(0, len(chunks), INGESTION_BATCH_SIZE):
                batch = chunks[start : start + INGESTION_BATCH_SIZE]
                vectors = await self._embedder.embed_documents(
                    [c.embedding_input for c in batch]
                )
                if len(vectors) != len(batch) or any(
                    not _valid_vector(v) for v in vectors
                ):
                    raise EmbeddingError(EmbeddingErrorCode.INVALID_OUTPUT)
                staged = [
                    StagedChunk(c, v) for c, v in zip(batch, vectors, strict=True)
                ]
                if not await self._index.stage(claim, staged):
                    return False
            try:
                completed = await self._index.activate(
                    claim, document.page_count, len(chunks), self._embedder.identity
                )
            except ActivationUncertain:
                try:
                    state = await self._index.reconcile(claim, source)
                except Exception:
                    log.warning("ingestion_activation_reconciliation_deferred")
                    return False
                if state is ActivationState.RUNNING:
                    await self._jobs.fail(claim, Failure.TRANSIENT)
                completed = state is ActivationState.COMMITTED
            if completed:
                log.info("ingestion_activated")
            return completed
        except PdfValidationError as exc:
            await self._jobs.fail(claim, Failure.PERMANENT, code=exc.code)
        except ChunkingError:
            await self._jobs.fail(claim, Failure.PERMANENT, code=PdfErrorCode.MALFORMED)
        except ParserUnavailable as exc:
            await self._jobs.fail(claim, Failure.TRANSIENT, code=exc.code)
        except EmbeddingError as exc:
            permanent = exc.code in (
                EmbeddingErrorCode.INVALID_INPUT,
                EmbeddingErrorCode.INPUT_TOO_LARGE,
            )
            await self._jobs.fail(
                claim,
                Failure.PERMANENT if permanent else Failure.TRANSIENT,
                code=exc.code,
            )
        except Exception:
            # Database interruption or unexpected infrastructure failure. The live
            # fence still governs the retry; a failed fence is handled by recovery.
            log.warning("ingestion_processing_interrupted")
            try:
                await self._jobs.fail(claim, Failure.TRANSIENT)
            except Exception:
                log.warning("ingestion_retry_deferred_to_recovery")
        return False


def _valid_vector(vector: EmbeddingVector) -> bool:
    return (
        len(vector) == 384
        and all(map(isfinite, vector))
        and isclose(hypot(*vector), 1.0, abs_tol=1e-5)
    )
