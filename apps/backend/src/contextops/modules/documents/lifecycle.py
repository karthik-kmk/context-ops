import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from hashlib import sha256
from typing import Literal
from uuid import UUID, uuid4

from anyio import CancelScope
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from structlog import get_logger

from contextops.modules.identity.auth import AuthContext, AuthError, unauthenticated
from contextops.modules.identity.postgres import PostgresPreAuthLookup
from contextops.shared.database import AuthorizationContext, UnitOfWork

from .domain import DocumentVersionMetadata, NewDocumentVersion, VersionStatus
from .postgres import PostgresDocumentRepository, PostgresDocumentVersionRepository
from .storage import DocumentStorage, PdfValidationError, StorageError, source_key
from .upload import authorize_visibility

Operation = Literal["retry", "reindex"]
_KEY = re.compile(r"[!-~]{1,128}")
_LOG = get_logger()


def not_found() -> AuthError:
    return AuthError(404, "DOCUMENT_NOT_FOUND", "Document not found.")


def file_unavailable() -> AuthError:
    return AuthError(404, "DOCUMENT_FILE_UNAVAILABLE", "Document file is unavailable.")


@dataclass(frozen=True, slots=True)
class DownloadSource:
    version_id: UUID
    filename: str
    key: str


@dataclass(frozen=True, slots=True)
class LifecycleReceipt:
    document_id: UUID
    version_id: UUID
    version_number: int


async def _source(
    session: AsyncSession, document: UUID, version: UUID | None
) -> DownloadSource:
    row = (
        await session.execute(
            text(
                "SELECT * FROM knowledge.document_download_source(:document, :version)"
            ),
            {"document": document, "version": version},
        )
    ).one_or_none()
    if row is None:
        raise file_unavailable()
    return DownloadSource(row.version_id, row.original_filename, row.storage_key)


class DocumentLifecycle:
    def __init__(self, uow: UnitOfWork, storage: DocumentStorage | None) -> None:
        self._uow = uow
        self.storage = storage

    @asynccontextmanager
    async def _session(self, actor: AuthContext) -> AsyncIterator[AsyncSession]:
        try:
            async with self._uow.authenticated(
                AuthorizationContext(actor.tenant_id, actor.user_id)
            ) as session:
                yield session
        except PermissionError:
            raise unauthenticated() from None

    async def download(
        self, actor: AuthContext, document: UUID, version: UUID | None
    ) -> DownloadSource:
        async with self._session(actor) as session:
            if await PostgresDocumentRepository(session).get(document) is None:
                raise not_found()
            return await _source(session, document, version)

    async def delete(
        self, actor: AuthContext, digest: bytes, document: UUID, correlation: UUID
    ) -> None:
        async with self._session(actor) as session:
            await self._lock_document(session, actor, digest, document)
            if not await session.scalar(
                text("SELECT knowledge.soft_delete_document(:id)"), {"id": document}
            ):
                raise not_found()
            await self._enqueue(
                session, actor, document, "DOCUMENT_CLEANUP", 1, correlation
            )
            await self._audit(session, actor, document, "deleted", correlation)

    async def start(
        self,
        actor: AuthContext,
        digest: bytes,
        document: UUID,
        operation: Operation,
        key: str,
        correlation: UUID,
    ) -> LifecycleReceipt:
        if _KEY.fullmatch(key) is None:
            raise AuthError(422, "VALIDATION_ERROR", "Invalid Idempotency-Key.")
        parameters = {
            "tenant": actor.tenant_id,
            "owner": actor.user_id,
            "key": sha256(key.encode("ascii")).digest(),
            "operation": operation,
            "document": document,
        }
        if operation == "retry":
            async with self._session(actor) as session:
                replay = await self._prepare(
                    session, actor, digest, document, parameters
                )
                if replay is not None:
                    return replay
                latest = await self._latest(session, document, operation)
                generation = await session.scalar(
                    text(
                        "SELECT knowledge.retry_document_version(:document, :version)"
                    ),
                    {"document": document, "version": latest.id},
                )
                if generation is None:
                    raise self._ineligible(operation)
                receipt = LifecycleReceipt(document, latest.id, latest.version_number)
                await self._record(
                    session, actor, parameters, receipt, generation, correlation
                )
                return receipt
        return await self._reindex(actor, digest, document, parameters, correlation)

    async def _reindex(
        self,
        actor: AuthContext,
        digest: bytes,
        document: UUID,
        parameters: dict[str, object],
        correlation: UUID,
    ) -> LifecycleReceipt:
        async with self._session(actor) as session:
            replay = await self._prepare(session, actor, digest, document, parameters)
            if replay is not None:
                return replay
            await self._latest(session, document, "reindex")
            active = await PostgresDocumentVersionRepository(session).get_active(
                document
            )
            if active is None:
                raise self._ineligible("reindex")
            original = await _source(session, document, active.id)
        if self.storage is None:
            raise file_unavailable()
        version_id = uuid4()
        key = source_key(actor.tenant_id, document, version_id)
        published = False
        preserve = False
        try:
            try:
                async with self.storage.open(original.key) as chunks:
                    stored = await self.storage.put(key, chunks)
                    published = True
            except (StorageError, PdfValidationError):
                raise file_unavailable() from None
            async with self._session(actor) as session:
                replay = await self._prepare(
                    session, actor, digest, document, parameters
                )
                if replay is not None:
                    return replay
                latest = await self._latest(session, document, "reindex")
                current = await PostgresDocumentVersionRepository(session).get_active(
                    document
                )
                if current is None or current.id != original.version_id:
                    raise self._ineligible("reindex")
                version = NewDocumentVersion(
                    version_id,
                    document,
                    latest.version_number + 1,
                    original.filename,
                    stored.byte_count,
                    stored.checksum,
                )
                await PostgresDocumentVersionRepository(session).create(version, {})
                receipt = LifecycleReceipt(document, version.id, version.version_number)
                await self._record(session, actor, parameters, receipt, 1, correlation)
                preserve = True
            return receipt
        except DBAPIError as error:
            if not error.connection_invalidated and (
                isinstance(error, IntegrityError)
                or getattr(error.orig, "sqlstate", None) in {"40001", "40P01"}
            ):
                preserve = False
            raise
        finally:
            if published and not preserve:
                with CancelScope(shield=True):
                    try:
                        await self.storage.delete(key)
                    except Exception:
                        _LOG.warning(
                            "document_reindex_source_cleanup_failed",
                            correlation_id=str(correlation),
                        )

    async def _prepare(
        self,
        session: AsyncSession,
        actor: AuthContext,
        digest: bytes,
        document: UUID,
        parameters: dict[str, object],
    ) -> LifecycleReceipt | None:
        key = parameters["key"]
        assert isinstance(key, bytes)
        lock_material = (
            b"document-lifecycle:" + actor.tenant_id.bytes + actor.user_id.bytes
        )
        lock_material += str(parameters["operation"]).encode() + key
        await session.execute(
            text("SELECT pg_advisory_xact_lock(:lock)"),
            {"lock": int.from_bytes(sha256(lock_material).digest()[:8], signed=True)},
        )
        await self._lock_document(session, actor, digest, document)
        row = (
            await session.execute(
                text("""
            SELECT document_id, version_id, version_number FROM knowledge.document_lifecycle_requests
            WHERE tenant_id = :tenant AND owner_user_id = :owner AND operation = :operation AND key_hash = :key
        """),
                parameters,
            )
        ).one_or_none()
        if row is None:
            return None
        if row.document_id != document:
            raise AuthError(
                409,
                "IDEMPOTENCY_CONFLICT",
                "Idempotency-Key was used for another document.",
            )
        return LifecycleReceipt(row.document_id, row.version_id, row.version_number)

    @staticmethod
    async def _lock_document(
        session: AsyncSession, actor: AuthContext, digest: bytes, document: UUID
    ) -> None:
        current = await PostgresPreAuthLookup(session).resolve_session(digest)
        if current is None or (
            current.tenant_id,
            current.user_id,
            current.session_id,
        ) != (
            actor.tenant_id,
            actor.user_id,
            actor.session_id,
        ):
            raise unauthenticated()
        AuthContext(
            current.tenant_id,
            current.user_id,
            current.role,
            current.session_id,
            current.must_change_password,
        ).require_password_changed()
        row = await PostgresDocumentRepository(session).get(document)
        if row is None:
            raise not_found()
        authorize_visibility(current.role, row.visibility)
        if not await session.scalar(
            text("""
            SELECT id FROM knowledge.documents
            WHERE tenant_id = :tenant AND id = :document AND deleted_at IS NULL FOR UPDATE
        """),
            {"tenant": actor.tenant_id, "document": document},
        ):
            raise not_found()

    @staticmethod
    def _ineligible(operation: Operation) -> AuthError:
        return AuthError(
            409,
            f"DOCUMENT_{operation.upper()}_NOT_ALLOWED",
            "Document is not eligible for this operation.",
        )

    async def _latest(
        self, session: AsyncSession, document: UUID, operation: Operation
    ) -> DocumentVersionMetadata:
        versions = await PostgresDocumentVersionRepository(session).list(
            document, limit=1
        )
        if not versions:
            raise self._ineligible(operation)
        latest = versions[0]
        if await session.scalar(
            text("""
            SELECT EXISTS (
                SELECT 1 FROM knowledge.document_versions
                WHERE document_id = :document AND status IN ('PENDING', 'PROCESSING')
            )
        """),
            {"document": document},
        ):
            raise AuthError(
                409, "INGESTION_ALREADY_ACTIVE", "Document ingestion is already active."
            )
        if operation == "retry" and latest.status is not VersionStatus.FAILED:
            raise self._ineligible(operation)
        return latest

    async def _record(
        self,
        session: AsyncSession,
        actor: AuthContext,
        parameters: dict[str, object],
        receipt: LifecycleReceipt,
        generation: int,
        correlation: UUID,
    ) -> None:
        job = "DOCUMENT_REINDEX" if receipt.version_number > 1 else "DOCUMENT_INGESTION"
        await self._enqueue(
            session, actor, receipt.version_id, job, generation, correlation
        )
        await self._audit(
            session,
            actor,
            receipt.document_id,
            str(parameters["operation"]) + "_requested",
            correlation,
        )
        await session.execute(
            text("""
            INSERT INTO knowledge.document_lifecycle_requests
                (tenant_id, owner_user_id, operation, key_hash, document_id, version_id, version_number)
            VALUES (:tenant, :owner, :operation, :key, :document, :version, :number)
        """),
            {
                **parameters,
                "version": receipt.version_id,
                "number": receipt.version_number,
            },
        )

    @staticmethod
    async def _enqueue(
        session: AsyncSession,
        actor: AuthContext,
        resource: UUID,
        job_type: str,
        generation: int,
        correlation: UUID,
    ) -> None:
        cleanup = job_type == "DOCUMENT_CLEANUP"
        job_id = uuid4()
        payload = {
            "tenant": actor.tenant_id,
            "owner": actor.user_id,
            "job": job_id,
            "resource": resource,
            "job_type": job_type,
            "correlation": correlation,
            "queue": "maintenance" if cleanup else "ingestion",
            "attempts": 5 if cleanup else 3,
            "aggregate": "document" if cleanup else "document_version",
            "dedupe": f"{job_type.lower().replace('_', '-')}:{resource}:{generation}",
        }
        await session.execute(
            text("""
            INSERT INTO infra.jobs (id, tenant_id, owner_user_id, job_type, resource_id, queue_name,
              deduplication_key, max_attempts, available_at, correlation_id)
            VALUES (:job, :tenant, :owner, :job_type, :resource, :queue, :dedupe, :attempts, now(), :correlation)
        """),
            payload,
        )
        await session.execute(
            text("""
            INSERT INTO infra.outbox_events (tenant_id, job_id, event_type, aggregate_type, aggregate_id, payload, available_at)
            VALUES (:tenant, :job, 'job.requested', :aggregate, :resource,
                    jsonb_build_object('schema_version', 1, 'job_id', CAST(:job AS uuid)), now())
        """),
            payload,
        )

    @staticmethod
    async def _audit(
        session: AsyncSession,
        actor: AuthContext,
        document: UUID,
        event: str,
        correlation: UUID,
    ) -> None:
        await session.execute(
            text("""
            INSERT INTO audit.events (tenant_id, actor_user_id, actor_type, event_type, resource_type,
              resource_id, outcome, metadata, correlation_id)
            VALUES (:tenant, :owner, 'USER', :event, 'document', :document, 'SUCCESS', '{}'::jsonb, :correlation)
        """),
            {
                "tenant": actor.tenant_id,
                "owner": actor.user_id,
                "event": f"document.{event}",
                "document": document,
                "correlation": correlation,
            },
        )
