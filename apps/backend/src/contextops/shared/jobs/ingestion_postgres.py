from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from enum import StrEnum
from typing import NamedTuple, cast
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from contextops.shared.database import AuthorizationContext, UnitOfWork
from contextops.shared.jobs.application import Failure, IngestionClaim, retry_delay

_LOOKUP = text("""
    SELECT tenant_id, owner_user_id FROM infra.lookup_job_owner(:job)
    WHERE queue_name = 'ingestion'
""")

_LOCK_DOCUMENT = text("""
    SELECT d.id FROM infra.jobs AS j
    JOIN knowledge.document_versions AS v ON (v.tenant_id, v.id) = (j.tenant_id, j.resource_id)
    JOIN knowledge.documents AS d ON (d.tenant_id, d.id) = (v.tenant_id, v.document_id)
    WHERE j.id = :job AND j.queue_name = 'ingestion' AND d.deleted_at IS NULL
    FOR NO KEY UPDATE OF d
""")

_LOCK_JOB = text("""
    SELECT j.resource_id, v.ingestion_generation, j.attempt_count, j.max_attempts,
           j.claim_token, j.correlation_id, v.status, d.active_version_id, d.id, d.tenant_id
    FROM infra.jobs AS j
    JOIN knowledge.document_versions AS v ON (v.tenant_id, v.id) = (j.tenant_id, j.resource_id)
    JOIN knowledge.documents AS d ON (d.tenant_id, d.id) = (v.tenant_id, v.document_id)
    WHERE j.id = :job AND j.queue_name = 'ingestion' AND d.id = :document AND d.deleted_at IS NULL
      AND j.deduplication_key = replace(lower(j.job_type), '_', '-') || ':' ||
                                v.id::text || ':' || v.ingestion_generation::text
    FOR NO KEY UPDATE OF j
""")

_START = text("""
    UPDATE infra.jobs
    SET status = 'RUNNING', attempt_count = attempt_count + 1, claim_token = gen_random_uuid(),
        lease_expires_at = clock_timestamp() + interval '60 seconds',
        last_heartbeat_at = clock_timestamp(), updated_at = clock_timestamp(),
        started_at = coalesce(started_at, clock_timestamp()), last_error_code = NULL
    WHERE id = :job AND status IN ('PENDING', 'QUEUED', 'RETRY_WAIT')
      AND available_at <= clock_timestamp() AND attempt_count < max_attempts
    RETURNING attempt_count, claim_token
""")

_HEARTBEAT = text("""
    UPDATE infra.jobs
    SET lease_expires_at = clock_timestamp() + interval '60 seconds',
        last_heartbeat_at = clock_timestamp(), updated_at = clock_timestamp()
    WHERE id = :job AND status = 'RUNNING' AND claim_token = :token
      AND attempt_count = :attempt AND lease_expires_at > clock_timestamp()
    RETURNING id
""")

_LIVE_FENCE = text("""
    SELECT 1 FROM infra.jobs
    WHERE id = :job AND status = 'RUNNING' AND claim_token = :token
      AND attempt_count = :attempt AND lease_expires_at > clock_timestamp()
""")

_FINISH = text("""
    UPDATE infra.jobs
    SET status = :status, claim_token = NULL, lease_expires_at = NULL,
        last_error_code = :error, updated_at = clock_timestamp(),
        completed_at = CASE WHEN CAST(:status AS varchar) = 'RETRY_WAIT' THEN NULL ELSE clock_timestamp() END,
        available_at = CASE WHEN CAST(:status AS varchar) = 'RETRY_WAIT'
            THEN clock_timestamp() + make_interval(secs => :delay) ELSE available_at END
    WHERE id = :job AND status = 'RUNNING' AND claim_token = :token AND attempt_count = :attempt
      AND CASE WHEN :recovering THEN lease_expires_at <= clock_timestamp()
               ELSE lease_expires_at > clock_timestamp() END
    RETURNING available_at
""")

_SET_VERSION = text("""
    UPDATE knowledge.document_versions
    SET status = :status, updated_at = clock_timestamp(), error_code = :error,
        processing_started_at = CASE WHEN CAST(:status AS varchar) = 'PROCESSING' THEN clock_timestamp()
                                     ELSE NULL END
    WHERE id = :version AND ingestion_generation = :generation
    RETURNING id
""")

_RETRY_OUTBOX = text("""
    INSERT INTO infra.outbox_events (
        tenant_id, job_id, job_attempt, event_type, aggregate_type, aggregate_id, payload, available_at
    )
    SELECT tenant_id, id, attempt_count, 'job.requested', 'document_version', resource_id,
           jsonb_build_object('schema_version', 1, 'job_id', id), :available_at
    FROM infra.jobs WHERE id = :job
""")


class _Job(NamedTuple):
    version: UUID
    generation: int
    attempt: int
    max_attempts: int
    token: UUID | None
    correlation: UUID
    version_status: str
    active_version: UUID | None
    document_id: UUID
    tenant_id: UUID

    def matches(self, claim: IngestionClaim) -> bool:
        return (self.version, self.generation, self.attempt, self.token) == (
            claim.version_id,
            claim.generation,
            claim.attempt,
            claim.token,
        )


class PostgresIngestionJobs:
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    @asynccontextmanager
    async def _locked(
        self, job_id: UUID
    ) -> AsyncIterator[tuple[AsyncSession, _Job] | None]:
        params = {"job": job_id}
        async with self._uow.unscoped() as session:
            owner = (await session.execute(_LOOKUP, params)).one_or_none()
        if owner is None or owner.tenant_id is None or owner.owner_user_id is None:
            yield None
            return

        # Resolve identity by durable job ID, then lock owner, document and job
        # in that order. The document lock serializes deletion and API retry.
        scope = AuthorizationContext(owner.tenant_id, owner.owner_user_id)
        entered = False
        try:
            async with self._uow.authenticated(scope) as session:
                entered = True
                if await session.scalar(
                    text("SELECT identity.lock_active_dispatch_owner()")
                ):
                    document = await session.scalar(_LOCK_DOCUMENT, params)
                    if document is not None:
                        row = (
                            await session.execute(
                                _LOCK_JOB, {**params, "document": document}
                            )
                        ).one_or_none()
                        if row is not None:
                            yield session, _Job(*row)
                            return
                yield None
        except PermissionError:
            if entered:
                raise
            yield None

    async def claim(self, job_id: UUID) -> IngestionClaim | None:
        async with self._locked(job_id) as locked:
            if locked is None:
                return None
            session, job = locked
            if job.version_status != "PENDING" or job.active_version == job.version:
                return None
            row = (await session.execute(_START, {"job": job_id})).one_or_none()
            if row is None:
                return None
            await self._set_version(session, job, "PROCESSING", None)
            return IngestionClaim(
                job_id,
                job.version,
                job.generation,
                row.attempt_count,
                row.claim_token,
                job.correlation,
            )

    async def heartbeat(self, claim: IngestionClaim) -> bool:
        async with self._locked(claim.job_id) as locked:
            if locked is None:
                return False
            session, job = locked
            return (
                job.matches(claim)
                and job.version_status == "PROCESSING"
                and job.active_version != job.version
                and await session.scalar(_HEARTBEAT, self._fence(claim)) is not None
            )

    async def complete(self, claim: IngestionClaim) -> bool:
        async with self._locked(claim.job_id) as locked:
            if locked is None:
                return False
            session, job = locked
            return (
                job.matches(claim)
                and job.version_status == "READY"
                and job.active_version == job.version
                and await self._finish(session, claim, "SUCCEEDED", None) is not None
            )

    @asynccontextmanager
    async def lock_processing(
        self, claim: IngestionClaim
    ) -> AsyncIterator[tuple[AsyncSession, UUID, UUID, UUID | None] | None]:
        async with self._locked(claim.job_id) as locked:
            if locked is not None:
                session, job = locked
                if (
                    job.matches(claim)
                    and job.version_status == "PROCESSING"
                    and job.active_version != job.version
                    and await self.has_live_fence(session, claim)
                ):
                    yield session, job.tenant_id, job.document_id, job.active_version
                    return
            yield None

    async def has_live_fence(
        self, session: AsyncSession, claim: IngestionClaim
    ) -> bool:
        return await session.scalar(_LIVE_FENCE, self._fence(claim)) is not None

    async def complete_locked(
        self, session: AsyncSession, claim: IngestionClaim
    ) -> bool:
        return await self._finish(session, claim, "SUCCEEDED", None) is not None

    async def fail(
        self, claim: IngestionClaim, failure: Failure, *, code: StrEnum | None = None
    ) -> bool:
        if failure not in (Failure.TRANSIENT, Failure.PERMANENT):
            raise ValueError("Use recovery for an expired lease")
        async with self._locked(claim.job_id) as locked:
            if locked is None:
                return False
            session, job = locked
            return job.matches(claim) and await self._fail_locked(
                session, job, claim, failure, code=code
            )

    async def expired(self, after: UUID | None) -> list[UUID]:
        async with self._uow.unscoped() as session:
            result = await session.scalars(
                text("SELECT infra.expired_ingestion_jobs(:after)"), {"after": after}
            )
            return list(result)

    async def recover(self, job_id: UUID) -> bool:
        async with self._locked(job_id) as locked:
            if locked is None:
                return False
            session, job = locked
            if job.token is None:
                return False
            claim = IngestionClaim(
                job_id,
                job.version,
                job.generation,
                job.attempt,
                job.token,
                job.correlation,
            )
            if job.version_status == "READY" and job.active_version == job.version:
                return (
                    await self._finish(
                        session, claim, "SUCCEEDED", None, recovering=True
                    )
                    is not None
                )
            return await self._fail_locked(session, job, claim, Failure.LEASE_EXPIRED)

    async def _fail_locked(
        self,
        session: AsyncSession,
        job: _Job,
        claim: IngestionClaim,
        failure: Failure,
        *,
        code: StrEnum | None = None,
    ) -> bool:
        if job.version_status != "PROCESSING" or job.active_version == job.version:
            return False
        retry = failure != Failure.PERMANENT and job.attempt < job.max_attempts
        available = await self._finish(
            session,
            claim,
            "RETRY_WAIT" if retry else "FAILED",
            code if code is not None else failure,
            delay=retry_delay(job.attempt) if retry else 0,
            recovering=failure == Failure.LEASE_EXPIRED,
        )
        if available is None:
            return False
        await session.execute(
            text(
                "DELETE FROM knowledge.document_chunks WHERE document_version_id = :version"
            ),
            {"version": job.version},
        )
        await self._set_version(
            session,
            job,
            "PENDING" if retry else "FAILED",
            code if code is not None else failure,
        )
        if retry:
            await session.execute(
                _RETRY_OUTBOX, {"job": claim.job_id, "available_at": available}
            )
        return True

    @staticmethod
    async def _set_version(
        session: AsyncSession, job: _Job, status: str, error: StrEnum | None
    ) -> None:
        if (
            await session.scalar(
                _SET_VERSION,
                {
                    "version": job.version,
                    "generation": job.generation,
                    "status": status,
                    "error": error.value if error is not None else None,
                },
            )
            is None
        ):
            raise RuntimeError("Locked ingestion version could not be updated")

    @staticmethod
    def _fence(claim: IngestionClaim) -> dict[str, UUID | int]:
        return {"job": claim.job_id, "token": claim.token, "attempt": claim.attempt}

    async def _finish(
        self,
        session: AsyncSession,
        claim: IngestionClaim,
        status: str,
        error: StrEnum | None,
        *,
        delay: float = 0,
        recovering: bool = False,
    ) -> datetime | None:
        return cast(
            datetime | None,
            await session.scalar(
                _FINISH,
                {
                    **self._fence(claim),
                    "status": status,
                    "error": error.value if error is not None else None,
                    "delay": delay,
                    "recovering": recovering,
                },
            ),
        )
