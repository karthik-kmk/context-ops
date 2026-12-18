"""Fenced action jobs. The only outbound write follows a committed DISPATCHING record."""

import asyncio
from dataclasses import dataclass
from uuid import UUID, uuid4, uuid5

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

from contextops.modules.agent.action_events import awaiting_action, complete_action
from contextops.modules.agent.graph import Busy, PostgresAgentGraph
from contextops.modules.integrations.mail import ConnectionRef
from contextops.shared.database import AuthorizationContext, UnitOfWork
from contextops.shared.jobs.application import HEARTBEAT_SECONDS

from .gmail_write import UNKNOWN, Attempt, GmailWriter, Outcome
from .jobs import schedule
from .proposals import DispatchRequest, payload_hash

RECONCILIATION_DELAYS = (30, 120, 600, 1200, 2400)


@dataclass(frozen=True)
class Claim:
    owner: AuthorizationContext
    job: UUID
    token: UUID
    kind: str
    action: UUID
    execution: UUID | None
    version: UUID
    correlation: UUID
    attempt: Attempt | None


async def lock_action(db: AsyncSession, job: UUID) -> RowMapping | None:
    if not await db.scalar(text("SELECT identity.lock_active_dispatch_owner()")):
        raise PermissionError
    # Resolve only an owner-visible job. Re-read authoritative state after acquiring locks.
    ids = (
        await db.execute(
            text("""SELECT a.id,a.execution_id,a.connection_id FROM infra.jobs j
        JOIN actions.actions a ON a.tenant_id=j.tenant_id AND a.user_id=j.owner_user_id
         AND CASE WHEN j.job_type='AGENT_RESUME' THEN a.execution_id ELSE a.id END=j.resource_id
        WHERE j.id=:job AND j.job_type IN ('AGENT_RESUME','ACTION_EXECUTION','ACTION_RECONCILIATION')"""),
            dict(job=job),
        )
    ).one_or_none()
    if not ids:
        return None
    params = dict(a=ids.id, c=ids.connection_id, e=ids.execution_id, job=job)
    await db.execute(
        text("SELECT id FROM integrations.connections WHERE id=:c FOR SHARE"), params
    )
    if ids.execution_id:
        await db.execute(
            text("""SELECT c.id FROM agent.conversations c JOIN agent.executions e ON e.conversation_id=c.id
            WHERE e.id=:e FOR UPDATE OF c"""),
            params,
        )
        await db.execute(
            text("SELECT id FROM agent.executions WHERE id=:e FOR UPDATE"), params
        )
    await db.execute(
        text("SELECT id FROM actions.actions WHERE id=:a FOR UPDATE"), params
    )
    await db.execute(
        text("SELECT id FROM actions.action_attempts WHERE action_id=:a FOR UPDATE"),
        params,
    )
    return (
        (
            await db.execute(
                text("""
        SELECT a.id,a.action_type,a.execution_id,a.current_version_id,a.status,a.connection_id,a.connection_version,
         a.expires_at<=clock_timestamp() OR p.valid_until<=clock_timestamp() AS expired,
         c.status='CONNECTED' AND c.connection_version=a.connection_version AND c.provider='GMAIL' AS connected,
         v.payload,v.payload_hash,p.id AS approval,p.decision='APPROVED' AND p.approved_by_user_id=a.user_id
           AND p.decided_at BETWEEN a.created_at AND clock_timestamp() AND p.valid_until<=a.expires_at
           AND v.payload_schema_version=1 AS approved,
         e.status AS execution_status,e.cancel_requested_at,chat.deleted_at,chat.mode,
         x.id AS attempt,x.status AS attempt_status,x.dispatch_started_at,x.action_version_id AS attempted_version,
         x.approval_id AS attempted_approval,x.reconciliation_count,j.job_type,j.correlation_id,
         j.attempt_count,j.max_attempts,j.claim_token,j.status AS job_status,j.lease_expires_at>clock_timestamp() AS live
        FROM actions.actions a JOIN integrations.connections c ON c.id=a.connection_id
        JOIN actions.action_versions v ON v.id=a.current_version_id AND v.action_id=a.id
        LEFT JOIN actions.action_approvals p ON p.action_version_id=v.id AND p.action_id=a.id AND p.payload_hash=v.payload_hash
        LEFT JOIN agent.executions e ON e.id=a.execution_id
        LEFT JOIN agent.conversations chat ON chat.id=e.conversation_id
        LEFT JOIN LATERAL (SELECT * FROM actions.action_attempts WHERE action_id=a.id ORDER BY attempt_number DESC LIMIT 1) x ON true
        JOIN infra.jobs j ON j.id=:job AND j.owner_user_id=a.user_id AND j.tenant_id=a.tenant_id
        WHERE a.id=:a AND j.resource_id=CASE WHEN j.job_type='AGENT_RESUME' THEN a.execution_id ELSE a.id END
        FOR UPDATE OF j
    """),
                params,
            )
        )
        .mappings()
        .one_or_none()
    )


def valid(row: RowMapping) -> bool:
    ref = ConnectionRef(row["connection_id"], row["connection_version"])
    return bool(
        row["approved"]
        and row["connected"]
        and row["payload_hash"].hex()
        == payload_hash(row["action_type"], ref, row["payload"])
    )


async def audit(
    db: AsyncSession, claim: Claim, event: str, error: str | None = None
) -> None:
    await db.execute(
        text("""INSERT INTO audit.events(tenant_id,actor_type,event_type,resource_type,resource_id,outcome,metadata,correlation_id)
        VALUES(identity.current_tenant_id(),'SYSTEM',:event,'action',:a,:outcome,
        jsonb_strip_nulls(jsonb_build_object('version_id',CAST(:v AS uuid),'error_code',CAST(:error AS text))),:corr)"""),
        dict(
            event=event,
            a=claim.action,
            v=claim.version,
            error=error,
            corr=claim.correlation,
            outcome="UNCERTAIN"
            if error == "GMAIL_OUTCOME_UNCERTAIN"
            else "FAILURE"
            if error
            else "SUCCESS",
        ),
    )


class Lost(Exception):
    pass


async def close_job(
    db: AsyncSession, claim: Claim, status: str, error: str | None = None
) -> None:
    if not await db.scalar(
        text("""UPDATE infra.jobs SET status=:status,completed_at=clock_timestamp(),
        updated_at=clock_timestamp(),last_error_code=:error,lease_expires_at=NULL,claim_token=NULL
        WHERE id=:job AND status='RUNNING' AND claim_token=:token AND lease_expires_at>clock_timestamp()
        RETURNING id"""),
        dict(job=claim.job, token=claim.token, status=status, error=error),
    ):
        raise Lost


async def stop_before_dispatch(db: AsyncSession, claim: Claim, row: RowMapping) -> None:
    status = "EXPIRED" if row["expired"] else "FAILED"
    error = "ACTION_EXPIRED" if row["expired"] else "OPERATION_NOT_AUTHORIZED"
    await db.execute(
        text("""UPDATE actions.actions SET status=:s,updated_at=now(),completed_at=now()
        WHERE id=:a AND status IN ('APPROVED','EXECUTING')"""),
        dict(s=status, a=claim.action),
    )
    await db.execute(
        text("""UPDATE actions.action_attempts SET status='CANCELLED',completed_at=now()
        WHERE action_id=:a AND status='PREPARED' AND dispatch_started_at IS NULL"""),
        dict(a=claim.action),
    )
    await close_job(db, claim, "FAILED", error)
    await audit(db, claim, "action." + status.lower(), error)
    if claim.execution:
        await complete_action(
            db, claim.execution, claim.action, row["action_type"], status
        )


class ActionWorker:
    def __init__(
        self,
        uow: UnitOfWork,
        *,
        writer: GmailWriter | None = None,
        graph: PostgresAgentGraph | None = None,
    ):
        if (writer is None) == (graph is None):
            raise ValueError("Select one worker role")
        self.uow = uow
        self.writer = writer
        self.graph = graph

    async def claim(self, job: UUID, *, recover: bool = False) -> Claim | None:
        async with self.uow.unscoped() as db:
            info = (
                await db.execute(
                    text("""SELECT tenant_id,owner_user_id,job_type FROM infra.lookup_job_owner(:job)
                WHERE job_type IN ('ACTION_EXECUTION','ACTION_RECONCILIATION','AGENT_RESUME')"""),
                    dict(job=job),
                )
            ).one_or_none()
        if not info or (info.job_type == "AGENT_RESUME") != (self.graph is not None):
            return None
        owner = AuthorizationContext(info.tenant_id, info.owner_user_id)
        async with self.uow.authenticated(owner) as db:
            row = await lock_action(db, job)
            if not row or row["job_type"] != info.job_type:
                return None
            token = uuid4()
            if not await db.scalar(
                text("""UPDATE infra.jobs SET status='RUNNING',claim_token=:token,
                attempt_count=CASE WHEN :recover AND job_type<>'AGENT_RESUME' THEN attempt_count
                    ELSE least(max_attempts,attempt_count+1) END,
                started_at=coalesce(started_at,clock_timestamp()),last_heartbeat_at=clock_timestamp(),
                lease_expires_at=clock_timestamp()+interval '60 seconds',updated_at=clock_timestamp()
                WHERE id=:job AND ((:recover AND status='RUNNING' AND lease_expires_at<=clock_timestamp())
                    OR (NOT :recover AND status IN ('PENDING','QUEUED','RETRY_WAIT') AND available_at<=clock_timestamp()
                    AND attempt_count<max_attempts)) RETURNING id"""),
                dict(job=job, token=token, recover=recover),
            ):
                return None
            a, e, v = row["id"], row["execution_id"], row["current_version_id"]
            kind = info.job_type
            check = kind == "ACTION_RECONCILIATION"
            attempt_id = row["attempt"] or uuid4()
            claim = Claim(
                owner,
                job,
                token,
                kind,
                a,
                e,
                v,
                row["correlation_id"],
                None if self.graph else Attempt(owner, a, v, attempt_id, token, e),
            )
            if (
                not check
                and row["attempt_status"] == "DISPATCHING"
                and row["status"] == "EXECUTING"
            ):
                # Any prior dispatch boundary is irreversible, even if the grant was never consumed.
                await self.record(db, claim, row, UNKNOWN)
                return None
            if check:
                if not (
                    row["status"] == "UNCERTAIN"
                    and row["attempt_status"] == "UNCERTAIN"
                    and row["dispatch_started_at"]
                    and row["attempted_version"] == v
                    and row["attempted_approval"] == row["approval"]
                    and valid(row)
                ):
                    await close_job(
                        db, claim, "FAILED", "ACTION_RECONCILIATION_NOT_ALLOWED"
                    )
                    return None
                if recover:
                    # The expired read consumed this slot. Only the next durable
                    # job may perform another check, even after repeated crashes.
                    await self.record(db, claim, row, UNKNOWN)
                    return None
                return claim
            if (
                row["status"] not in ("APPROVED", "EXECUTING")
                or row["dispatch_started_at"]
            ):
                await close_job(db, claim, "CANCELLED")
                return None
            expected = "AWAITING_APPROVAL" if self.graph else "AWAITING_ACTION"
            if (
                not valid(row)
                or row["expired"]
                or (
                    e
                    and (
                        row["execution_status"] != expected
                        or row["cancel_requested_at"]
                        or row["deleted_at"]
                        or row["mode"] != "AGENT"
                    )
                )
            ):
                await stop_before_dispatch(db, claim, row)
                return None
            if self.graph:
                if recover and row["attempt_count"] >= row["max_attempts"]:
                    await stop_before_dispatch(db, claim, row)
                    return None
                return claim
            key = uuid5(a, str(v))
            params = dict(
                a=a,
                v=v,
                x=attempt_id,
                p=row["approval"],
                key=key,
                rfc=f"<{key}@contextops.invalid>",
            )
            if not row["attempt"]:
                await db.execute(
                    text("""INSERT INTO actions.action_attempts
                    (id,tenant_id,user_id,action_id,action_version_id,approval_id,attempt_number,status,operation_key,rfc_message_id,started_at)
                    VALUES(:x,identity.current_tenant_id(),identity.current_user_id(),:a,:v,:p,1,'PREPARED',:key,:rfc,clock_timestamp())"""),
                    params,
                )
            if not await db.scalar(
                text("""UPDATE actions.action_attempts SET status='DISPATCHING',dispatch_started_at=clock_timestamp()
                WHERE id=:x AND status='PREPARED' AND action_version_id=:v AND approval_id=:p
                AND dispatch_started_at IS NULL AND mcp_grant_jti IS NULL RETURNING id"""),
                params,
            ):
                await close_job(db, claim, "FAILED", "INVALID_ATTEMPT")
                return None
            await db.execute(
                text(
                    "UPDATE actions.actions SET status='EXECUTING',updated_at=now() WHERE id=:a"
                ),
                params,
            )
            await audit(db, claim, "action.dispatching")
            return claim

    async def record(
        self, db: AsyncSession, claim: Claim, row: RowMapping, result: Outcome
    ) -> None:
        check = claim.kind == "ACTION_RECONCILIATION"
        if check and (not valid(row) or result.status != "CONFIRMED"):
            result = UNKNOWN
        status = {
            "CONFIRMED": "SUCCEEDED",
            "NOT_EXECUTED": "FAILED",
            "UNKNOWN": "UNCERTAIN",
        }[result.status]
        provider = result.provider
        if status == "SUCCEEDED" and not provider:
            raise Lost
        if not claim.attempt or claim.attempt.attempt_id != row["attempt"]:
            raise Lost
        params = dict(
            status=status,
            a=claim.action,
            x=claim.attempt.attempt_id,
            error=result.code,
            check=check,
            message=provider.message_id if provider else None,
            thread=provider.thread_id if provider else None,
            draft=getattr(provider, "draft_id", None),
            expected="UNCERTAIN" if check else "DISPATCHING",
        )
        if not await db.scalar(
            text("""UPDATE actions.action_attempts SET status=:status,
            provider_message_id=coalesce(:message,provider_message_id),
            provider_thread_id=coalesce(:thread,provider_thread_id),
            provider_draft_id=coalesce(:draft,provider_draft_id),
            error_code=CASE WHEN :check AND CAST(:status AS varchar)='UNCERTAIN' THEN coalesce(error_code,:error) ELSE :error END,
            completed_at=clock_timestamp(),
            reconciliation_count=reconciliation_count+CASE WHEN :check THEN 1 ELSE 0 END,
            last_reconciled_at=CASE WHEN :check THEN clock_timestamp() ELSE last_reconciled_at END
            WHERE id=:x AND action_id=:a AND status=:expected RETURNING id"""),
            params,
        ):
            raise Lost
        if not await db.scalar(
            text("""UPDATE actions.actions SET status=:status,updated_at=clock_timestamp(),
            completed_at=CASE WHEN CAST(:status AS varchar)='UNCERTAIN' THEN NULL ELSE clock_timestamp() END
            WHERE id=:a AND status=CASE WHEN :check THEN 'UNCERTAIN' ELSE 'EXECUTING' END RETURNING id"""),
            params,
        ):
            raise Lost
        await close_job(
            db,
            claim,
            "SUCCEEDED" if check or status == "SUCCEEDED" else "FAILED",
            result.code,
        )
        await audit(
            db,
            claim,
            "action.reconciled" if check else "action." + status.lower(),
            result.code,
        )
        if claim.execution and not check:
            await complete_action(
                db, claim.execution, claim.action, row["action_type"], status
            )
        count = int(row["reconciliation_count"]) + int(check)
        if (
            status == "UNCERTAIN"
            and count < len(RECONCILIATION_DELAYS)
            and row["connected"]
        ):
            await schedule(
                db,
                claim.action,
                claim.correlation,
                check=True,
                delay=RECONCILIATION_DELAYS[count],
            )

    async def finish(
        self, claim: Claim, result: Outcome | DispatchRequest | None
    ) -> None:
        async with self.uow.authenticated(claim.owner) as db:
            row = await lock_action(db, claim.job)
            if (
                not row
                or row["claim_token"] != claim.token
                or not row["live"]
                or row["job_status"] != "RUNNING"
                or row["id"] != claim.action
                or row["current_version_id"] != claim.version
            ):
                raise Lost
            if claim.kind != "AGENT_RESUME":
                if not isinstance(result, Outcome):
                    raise Lost
                await self.record(db, claim, row, result)
                return
            if row["status"] != "APPROVED" or not claim.execution:
                await close_job(db, claim, "CANCELLED")
                return
            if (
                not isinstance(result, DispatchRequest)
                or not valid(row)
                or row["expired"]
                or row["execution_status"] != "AWAITING_APPROVAL"
                or row["cancel_requested_at"]
                or row["deleted_at"]
                or (
                    result.action_id,
                    result.execution_id,
                    result.version_id,
                    result.payload_hash,
                    result.approval_id,
                    result.connection,
                )
                != (
                    claim.action,
                    claim.execution,
                    claim.version,
                    row["payload_hash"].hex(),
                    row["approval"],
                    ConnectionRef(row["connection_id"], row["connection_version"]),
                )
            ):
                await stop_before_dispatch(db, claim, row)
                return
            await awaiting_action(db, claim.execution, claim.action)
            await schedule(db, claim.action, claim.correlation)
            await close_job(db, claim, "SUCCEEDED")

    async def heartbeat(self, claim: Claim) -> bool:
        async with self.uow.authenticated(claim.owner) as db:
            return bool(
                await db.scalar(
                    text("""UPDATE infra.jobs SET last_heartbeat_at=clock_timestamp(),
                updated_at=clock_timestamp(),lease_expires_at=clock_timestamp()+interval '60 seconds'
                WHERE id=:job AND claim_token=:token AND status='RUNNING' AND lease_expires_at>clock_timestamp()
                RETURNING id"""),
                    dict(job=claim.job, token=claim.token),
                )
            )

    async def execute(self, claim: Claim) -> Outcome | DispatchRequest | None:
        if self.graph and claim.execution:
            try:
                state = await self.graph.run(claim.owner, claim.execution)
                return state.dispatch
            except PermissionError:
                return None
        if self.writer and claim.attempt:
            if claim.kind == "ACTION_RECONCILIATION":
                return await self.writer.reconcile(claim.attempt)
            return await self.writer.dispatch(claim.attempt)
        raise Lost

    async def run(self, job: UUID, *, recover: bool = False) -> None:
        try:
            claim = await self.claim(job, recover=recover)
            if not claim:
                return
            task = asyncio.create_task(self.execute(claim))
            try:
                async with asyncio.timeout(190 if self.graph else 40):
                    while not (await asyncio.wait({task}, timeout=HEARTBEAT_SECONDS))[
                        0
                    ]:
                        if not await self.heartbeat(claim):
                            return
                    await self.finish(claim, await task)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        except PermissionError:
            if recover and self.writer:
                async with self.uow.unscoped() as db:
                    await db.execute(
                        text("SELECT infra.recover_inactive_dispatch(:job)"),
                        dict(job=job),
                    )
        except (Lost, Busy, TimeoutError):
            # A missing fence cannot authorize another call. Expiry recovery owns the result.
            return

    async def recover(self) -> None:
        after = None
        while True:
            async with self.uow.unscoped() as db:
                ids = (
                    await db.scalars(
                        text("SELECT * FROM infra.expired_action_jobs(:after,:resume)"),
                        dict(after=after, resume=self.graph is not None),
                    )
                ).all()
            for job in ids:
                await self.run(job, recover=True)
            if len(ids) < 50:
                return
            after = ids[-1]
