from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from hashlib import sha256
from hmac import compare_digest
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from contextops.modules.identity.auth import AuthContext, AuthError, unauthenticated
from contextops.modules.identity.postgres import PostgresPreAuthLookup
from contextops.shared.database import AuthorizationContext, UnitOfWork

from .domain import NewDocument, NewDocumentVersion, Visibility
from .postgres import PostgresDocumentRepository, PostgresDocumentVersionRepository
from .upload import UploadReceipt, UploadRolledBack, authorize_visibility

_LOOKUP = text("""
    SELECT fingerprint, document_id, version_id, name, visibility, created_at
    FROM knowledge.document_upload_requests
    WHERE tenant_id = :tenant AND owner_user_id = :owner AND key_hash = :key_hash
""")
_RECORD = text("""
    INSERT INTO knowledge.document_upload_requests
        (tenant_id, owner_user_id, key_hash, fingerprint, document_id, version_id,
         name, visibility, created_at)
    VALUES (:tenant, :owner, :key_hash, :fingerprint, :document_id, :version_id,
            :name, :visibility, :created_at)
""")
_JOB = text("""
    INSERT INTO infra.jobs
        (id, tenant_id, owner_user_id, job_type, resource_id, queue_name,
         deduplication_key, max_attempts, available_at, correlation_id)
    VALUES (:job, :tenant, :owner, 'DOCUMENT_INGESTION', :version,
            'ingestion', :deduplication_key, 3, now(), :correlation)
""")
_OUTBOX = text("""
    INSERT INTO infra.outbox_events
        (tenant_id, job_id, event_type, aggregate_type, aggregate_id, payload, available_at)
    VALUES (:tenant, :job, 'job.requested', 'document_version', :version,
            jsonb_build_object('schema_version', 1, 'job_id', CAST(:job AS uuid)), now())
""")
_AUDIT = text("""
    INSERT INTO audit.events
        (tenant_id, actor_user_id, actor_type, event_type, resource_type,
         resource_id, outcome, metadata, correlation_id)
    VALUES (:tenant, :owner, 'USER', 'document.uploaded', 'document',
            :document, 'SUCCESS', '{}'::jsonb, :correlation)
""")


class PostgresUploadStore:
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    @asynccontextmanager
    async def transaction(
        self, actor: AuthContext, session_digest: bytes
    ) -> AsyncIterator["PostgresUploadTransaction"]:
        try:
            async with self._uow.authenticated(
                AuthorizationContext(actor.tenant_id, actor.user_id)
            ) as session:
                yield PostgresUploadTransaction(session, actor, session_digest)
        except PermissionError:
            raise unauthenticated() from None
        except DBAPIError as error:
            sqlstate = getattr(error.orig, "sqlstate", "")
            if not error.connection_invalidated and (
                isinstance(error, IntegrityError) or sqlstate in {"40001", "40P01"}
            ):
                raise UploadRolledBack("Upload transaction rolled back") from None
            raise


class PostgresUploadTransaction:
    def __init__(
        self, session: AsyncSession, actor: AuthContext, session_digest: bytes
    ) -> None:
        self._session = session
        self._actor = actor
        self._session_digest = session_digest

    async def persist(
        self,
        document: NewDocument,
        version: NewDocumentVersion,
        key_hash: bytes,
        fingerprint: bytes,
        correlation: UUID,
    ) -> UploadReceipt:
        actor = self._actor
        lock_hash = sha256(
            b"document-upload:" + actor.tenant_id.bytes + actor.user_id.bytes + key_hash
        )
        lock_key = int.from_bytes(lock_hash.digest()[:8], signed=True)
        await self._session.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key}
        )
        current = await PostgresPreAuthLookup(self._session).resolve_session(
            self._session_digest
        )
        if current is None or (
            current.tenant_id,
            current.user_id,
            current.session_id,
        ) != (actor.tenant_id, actor.user_id, actor.session_id):
            raise unauthenticated()
        AuthContext(
            current.tenant_id,
            current.user_id,
            current.role,
            current.session_id,
            current.must_change_password,
        ).require_password_changed()
        authorize_visibility(current.role, document.visibility)

        scope = {
            "tenant": actor.tenant_id,
            "owner": actor.user_id,
            "key_hash": key_hash,
        }
        existing = (await self._session.execute(_LOOKUP, scope)).one_or_none()
        documents = PostgresDocumentRepository(self._session)
        if existing is not None:
            if not compare_digest(existing.fingerprint, fingerprint):
                raise AuthError(
                    409,
                    "IDEMPOTENCY_CONFLICT",
                    "Idempotency-Key was used for a different upload.",
                )
            if await documents.get(existing.document_id) is None:
                raise AuthError(404, "DOCUMENT_NOT_FOUND", "Document not found.")
            return UploadReceipt(
                existing.document_id,
                existing.name,
                Visibility(existing.visibility),
                existing.version_id,
                existing.created_at,
            )

        created = await documents.create(document)
        await PostgresDocumentVersionRepository(self._session).create(version, {})
        job_id = uuid4()
        await self._session.execute(
            _JOB,
            {
                **scope,
                "job": job_id,
                "version": version.id,
                "correlation": correlation,
                "deduplication_key": f"document-ingestion:{version.id}:1",
            },
        )
        await self._session.execute(
            _OUTBOX,
            {
                "tenant": actor.tenant_id,
                "job": job_id,
                "version": version.id,
            },
        )
        await self._session.execute(
            _AUDIT,
            {
                "tenant": actor.tenant_id,
                "owner": actor.user_id,
                "document": document.id,
                "correlation": correlation,
            },
        )
        await self._session.execute(
            _RECORD,
            {
                **scope,
                "fingerprint": fingerprint,
                "document_id": document.id,
                "version_id": version.id,
                "name": created.name,
                "visibility": created.visibility,
                "created_at": created.created_at,
            },
        )
        return UploadReceipt(
            created.id, created.name, created.visibility, version.id, created.created_at
        )
