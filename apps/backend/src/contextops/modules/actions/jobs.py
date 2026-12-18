"""Job creation is atomic with the caller's locked action transition."""

from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def schedule(
    db: AsyncSession,
    action: UUID,
    correlation: UUID,
    *,
    check: bool = False,
    delay: int = 0,
) -> bool:
    kind = "ACTION_RECONCILIATION" if check else "ACTION_EXECUTION"
    job = uuid4()
    params = dict(
        job=job,
        action=action,
        correlation=correlation,
        kind=kind,
        delay=delay,
        dedup=f"{kind}:{action}" + (f":{job}" if check else ""),
    )
    if check and await db.scalar(
        text("""SELECT 1 FROM infra.jobs WHERE resource_id=:action
        AND job_type='ACTION_RECONCILIATION' AND status IN ('PENDING','QUEUED','RUNNING','RETRY_WAIT')"""),
        params,
    ):
        return False
    await db.execute(
        text("""INSERT INTO infra.jobs(id,tenant_id,owner_user_id,job_type,resource_id,
        queue_name,deduplication_key,max_attempts,available_at,correlation_id)
        VALUES(:job,identity.current_tenant_id(),identity.current_user_id(),:kind,:action,'actions',
        :dedup,1,clock_timestamp()+make_interval(secs=>:delay),:correlation)"""),
        params,
    )
    await db.execute(
        text("""INSERT INTO infra.outbox_events(tenant_id,job_id,event_type,
        aggregate_type,aggregate_id,payload,available_at)
        VALUES(identity.current_tenant_id(),:job,'job.requested','action',:action,
        jsonb_build_object('schema_version',1,'job_id',CAST(:job AS uuid)),
        clock_timestamp()+make_interval(secs=>:delay))"""),
        params,
    )
    return True
