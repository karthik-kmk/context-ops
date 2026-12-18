from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from contextops.shared.database import UnitOfWork
from contextops.shared.jobs.application import Publication

_CLAIM = text("""
    WITH candidates AS (
        SELECT e.id, j.correlation_id
        FROM infra.outbox_events AS e
        JOIN infra.jobs AS j ON (j.tenant_id, j.id) = (e.tenant_id, e.job_id)
        WHERE ((j.queue_name = :queue AND j.job_type <> 'AGENT_RESUME')
               OR (:queue='resume' AND j.job_type='AGENT_RESUME' AND j.queue_name='interactive')) AND j.status IN ('PENDING', 'QUEUED', 'RETRY_WAIT')
          AND j.attempt_count < j.max_attempts AND j.available_at <= statement_timestamp()
          AND e.job_attempt = j.attempt_count AND e.payload ->> 'schema_version' = '1'
          AND (
              (e.status = 'PENDING' AND e.available_at <= statement_timestamp())
              OR (e.status = 'PUBLISHING' AND e.lease_expires_at <= statement_timestamp())
              OR (:include_lost AND j.status = 'QUEUED' AND e.status = 'PUBLISHED'
                  AND e.published_at <= statement_timestamp() - interval '60 seconds')
          )
        ORDER BY e.available_at, e.created_at, e.id
        FOR UPDATE OF e SKIP LOCKED LIMIT 50
    )
    UPDATE infra.outbox_events AS e
    SET status = 'PUBLISHING', claim_token = gen_random_uuid(),
        lease_expires_at = clock_timestamp() + interval '30 seconds',
        attempt_count = e.attempt_count + 1
    FROM candidates AS c WHERE e.id = c.id
    RETURNING e.id, e.job_id, e.claim_token, e.job_attempt, e.attempt_count, c.correlation_id
""")

_LOCK_QUEUEABLE_JOB = text("""
    SELECT id FROM infra.jobs
    WHERE id = :job AND status IN ('PENDING', 'QUEUED', 'RETRY_WAIT')
      AND attempt_count = :job_attempt
    FOR NO KEY UPDATE
""")

_ACK = text("""
    UPDATE infra.outbox_events
    SET status = 'PUBLISHED', published_at = clock_timestamp(), claim_token = NULL,
        lease_expires_at = NULL, last_error_code = NULL
    WHERE id = :event AND job_id = :job AND claim_token = :token
      AND status = 'PUBLISHING' AND lease_expires_at > clock_timestamp()
    RETURNING id
""")

_QUEUE = text("""
    UPDATE infra.jobs
    SET status = 'QUEUED', queued_at = clock_timestamp(), updated_at = clock_timestamp()
    WHERE id = :job AND status IN ('PENDING', 'QUEUED', 'RETRY_WAIT')
      AND attempt_count = :job_attempt
""")

_DEFER = text("""
    UPDATE infra.outbox_events
    SET status = 'PENDING', claim_token = NULL, lease_expires_at = NULL,
        last_error_code = 'BROKER_PUBLICATION_UNCONFIRMED',
        available_at = clock_timestamp() + make_interval(secs => :delay)
    WHERE id = :event AND job_id = :job AND claim_token = :token
      AND status = 'PUBLISHING' AND lease_expires_at > clock_timestamp()
    RETURNING id
""")

_RETIRE = text("""
    WITH obsolete AS (
        SELECT e.id FROM infra.outbox_events AS e
        JOIN infra.jobs AS j ON (j.tenant_id, j.id) = (e.tenant_id, e.job_id)
        WHERE ((j.queue_name = :queue AND j.job_type <> 'AGENT_RESUME')
               OR (:queue='resume' AND j.job_type='AGENT_RESUME' AND j.queue_name='interactive'))
          AND (j.status IN ('CANCELLED', 'FAILED', 'SUCCEEDED') OR e.job_attempt < j.attempt_count)
          AND (e.status = 'PENDING'
               OR (e.status = 'PUBLISHING' AND e.lease_expires_at <= statement_timestamp()))
        ORDER BY e.created_at, e.id
        FOR UPDATE OF e SKIP LOCKED LIMIT 50
    )
    UPDATE infra.outbox_events AS e
    SET status = 'FAILED', claim_token = NULL, lease_expires_at = NULL,
        last_error_code = 'JOB_PUBLICATION_OBSOLETE'
    FROM obsolete WHERE e.id = obsolete.id
""")


class PostgresOutbox:
    def __init__(self, uow: UnitOfWork, queue: str = "ingestion") -> None:
        self._uow = uow
        self._queue = queue

    async def _scope(self, session: AsyncSession) -> None:
        if self._queue in ("resume", "actions"):
            await session.execute(
                text("SELECT set_config('app.action_queue',:queue,true)"),
                dict(queue="interactive" if self._queue == "resume" else "actions"),
            )

    async def claim(self, *, include_lost: bool = False) -> list[Publication]:
        async with self._uow.unscoped() as session:
            await self._scope(session)
            if include_lost:
                await session.execute(_RETIRE, {"queue": self._queue})
            result = await session.execute(
                _CLAIM, {"include_lost": include_lost, "queue": self._queue}
            )
            return [Publication(*row) for row in result]

    async def acknowledge(self, claim: Publication) -> bool:
        params = {
            "event": claim.event_id,
            "job": claim.job_id,
            "token": claim.token,
            "job_attempt": claim.job_attempt,
        }
        async with self._uow.unscoped() as session:
            await self._scope(session)
            # Match deletion's job-before-outbox order and never regress an owner.
            queueable = await session.scalar(_LOCK_QUEUEABLE_JOB, params)
            acknowledged = await session.scalar(_ACK, params)
            if acknowledged is not None and queueable is not None:
                await session.execute(_QUEUE, params)
            return acknowledged is not None

    async def defer(self, claim: Publication, delay: float) -> bool:
        async with self._uow.unscoped() as session:
            await self._scope(session)
            return (
                await session.scalar(
                    _DEFER,
                    {
                        "event": claim.event_id,
                        "job": claim.job_id,
                        "token": claim.token,
                        "delay": delay,
                    },
                )
                is not None
            )
