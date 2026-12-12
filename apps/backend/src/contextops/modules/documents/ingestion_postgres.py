from collections.abc import Sequence

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from contextops.shared.database import AuthorizationContext, UnitOfWork
from contextops.shared.embedding import EmbeddingModel
from contextops.shared.jobs.application import IngestionClaim
from contextops.shared.jobs.ingestion_postgres import PostgresIngestionJobs

from .ingestion import (
    CHUNKING_VERSION,
    INGESTION_BATCH_SIZE,
    PARSER_VERSION,
    ActivationState,
    ActivationUncertain,
    IngestionSource,
    StagedChunk,
)
from .storage import PDF_MAX_PAGES, StoredSource

_STAGE = text("""
    INSERT INTO knowledge.document_chunks (
        tenant_id, document_id, document_version_id, position, content, section_path,
        section_heading, page_references, token_count, embedding_input_token_count,
        content_hash, embedding
    ) VALUES (
        :tenant, :document, :version, :position, :content, :section_path, :section_heading,
        :pages, :tokens, :input_tokens, :hash,
        public.array_to_vector(CAST(:vector AS real[]), 384, false)
    )
""")

_READY = text("""
    UPDATE knowledge.document_versions
    SET status = 'READY', page_count = :pages, chunk_count = :count,
        parser_version = :parser, chunking_version = :chunker,
        embedding_model = :model, embedding_model_revision = :revision,
        embedding_dimensions = :dimensions, error_code = NULL,
        indexed_at = clock_timestamp(), updated_at = clock_timestamp()
    WHERE id = :version AND status = 'PROCESSING' RETURNING id
""")

_AUDIT = text("""
    INSERT INTO audit.events (tenant_id, actor_type, event_type, resource_type,
                              resource_id, outcome, metadata, correlation_id)
    VALUES (:tenant, 'SYSTEM', 'document.ingestion_activated', 'document_version',
            :version, 'SUCCESS',
            jsonb_build_object('page_count', CAST(:pages AS integer),
                               'chunk_count', CAST(:count AS integer),
                               'embedding_input_format', CAST(:input_format AS text)),
            :correlation)
""")


class _FenceLost(Exception):
    pass


class PostgresIngestionIndex:
    def __init__(self, uow: UnitOfWork, jobs: PostgresIngestionJobs) -> None:
        self._uow = uow
        self._jobs = jobs

    async def prepare(self, claim: IngestionClaim) -> IngestionSource | None:
        try:
            return await self._prepare(claim)
        except _FenceLost:
            return None

    async def _prepare(self, claim: IngestionClaim) -> IngestionSource | None:
        async with self._jobs.lock_processing(claim) as locked:
            if locked is None:
                return None
            session, tenant, document, _ = locked
            params = {"version": claim.version_id}
            source = (
                await session.execute(
                    text("""
                        SELECT storage_key, file_size_bytes, checksum, identity.current_user_id() AS owner
                        FROM knowledge.document_versions WHERE id = :version
                    """),
                    params,
                )
            ).one()
            await session.execute(
                text(
                    "DELETE FROM knowledge.document_chunks WHERE document_version_id = :version"
                ),
                params,
            )
            if not await self._jobs.has_live_fence(session, claim):
                raise _FenceLost
            return IngestionSource(
                tenant,
                source.owner,
                document,
                source.storage_key,
                StoredSource(source.file_size_bytes, source.checksum),
            )

    async def stage(self, claim: IngestionClaim, chunks: Sequence[StagedChunk]) -> bool:
        if not 1 <= len(chunks) <= INGESTION_BATCH_SIZE:
            raise ValueError("Invalid staging batch size")
        try:
            async with self._jobs.lock_processing(claim) as locked:
                if locked is None:
                    return False
                session, tenant, document, _ = locked
                entries = [
                    {
                        "tenant": tenant,
                        "document": document,
                        "version": claim.version_id,
                        "position": item.chunk.position,
                        "content": item.chunk.content,
                        "section_path": list(item.chunk.section_path),
                        "section_heading": item.chunk.section_heading,
                        "pages": list(item.chunk.page_references),
                        "tokens": item.chunk.token_count,
                        "input_tokens": item.chunk.embedding_input_token_count,
                        "hash": item.chunk.content_hash,
                        "vector": list(item.vector),
                    }
                    for item in chunks
                ]
                await session.execute(_STAGE, entries)
                if not await self._jobs.has_live_fence(session, claim):
                    raise _FenceLost
                return True
        except _FenceLost:
            return False

    async def activate(
        self,
        claim: IngestionClaim,
        page_count: int,
        chunk_count: int,
        model: EmbeddingModel,
    ) -> bool:
        if (
            not 1 <= page_count <= PDF_MAX_PAGES
            or chunk_count <= 0
            or model.dimensions != 384
        ):
            raise ValueError("Invalid ingestion activation metadata")
        try:
            async with self._jobs.lock_processing(claim) as locked:
                if locked is None:
                    return False
                session, tenant, document, previous = locked
                params = {
                    "tenant": tenant,
                    "document": document,
                    "version": claim.version_id,
                    "previous": previous,
                    "pages": page_count,
                    "count": chunk_count,
                    "model": model.name,
                    "revision": model.revision,
                    "dimensions": model.dimensions,
                    "input_format": model.input_format,
                    "parser": PARSER_VERSION,
                    "chunker": CHUNKING_VERSION,
                    "correlation": claim.correlation_id,
                }
                complete = await session.scalar(
                    text("""
                        SELECT count(*) = CAST(:count AS integer) AND min(position) = 0
                            AND max(position) = CAST(:count AS integer) - 1
                            AND coalesce(max(page), 0) <= :pages
                        FROM knowledge.document_chunks AS c
                        LEFT JOIN LATERAL (
                            SELECT max(ref) AS page FROM unnest(c.page_references) AS ref
                        ) AS provenance ON true
                        WHERE c.document_version_id = :version
                    """),
                    params,
                )
                if not complete:
                    raise ValueError("Incomplete ingestion staging")
                if await session.scalar(_READY, params) is None:
                    raise _FenceLost
                if previous is not None:
                    superseded = await session.scalar(
                        text("""
                            UPDATE knowledge.document_versions SET status = 'SUPERSEDED',
                                updated_at = clock_timestamp()
                            WHERE id = :previous AND document_id = :document AND status = 'READY'
                            RETURNING id
                        """),
                        params,
                    )
                    if superseded is None:
                        raise ValueError(
                            "Active ingestion version could not be superseded"
                        )
                activated = await session.scalar(
                    text("""
                        UPDATE knowledge.documents SET active_version_id = :version,
                            updated_at = clock_timestamp()
                        WHERE id = :document RETURNING id
                    """),
                    params,
                )
                if activated is None:
                    raise _FenceLost
                await session.execute(_AUDIT, params)
                if not await self._jobs.complete_locked(session, claim):
                    raise _FenceLost
                return True
        except _FenceLost:
            return False
        except (DBAPIError, TimeoutError):
            raise ActivationUncertain from None

    async def reconcile(
        self, claim: IngestionClaim, source: IngestionSource
    ) -> ActivationState:
        scope = AuthorizationContext(source.tenant_id, source.owner_id)
        try:
            async with self._uow.authenticated(scope) as session:
                state = await session.scalar(
                    text("""
                        SELECT CASE
                            WHEN j.status = 'SUCCEEDED' THEN 'committed'
                            WHEN j.status = 'RUNNING' AND j.claim_token = :token
                                AND j.attempt_count = :attempt AND v.status = 'PROCESSING'
                                AND d.deleted_at IS NULL
                                AND j.lease_expires_at > clock_timestamp() THEN 'running'
                            ELSE 'lost'
                        END
                        FROM infra.jobs AS j
                        LEFT JOIN knowledge.document_versions AS v ON (v.id, v.tenant_id) = (j.resource_id, j.tenant_id)
                        LEFT JOIN knowledge.documents AS d ON (d.id, d.tenant_id) = (v.document_id, v.tenant_id)
                        WHERE j.id = :job AND j.resource_id = :version
                    """),
                    {
                        "job": claim.job_id,
                        "version": claim.version_id,
                        "token": claim.token,
                        "attempt": claim.attempt,
                    },
                )
                return (
                    ActivationState(state)
                    if state is not None
                    else ActivationState.LOST
                )
        except PermissionError:
            return ActivationState.LOST
