from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, NoReturn
from uuid import UUID, uuid4

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

from contextops.modules.agent.cursor import Cursor
from contextops.modules.identity.auth import AuthContext, AuthError, unauthenticated
from contextops.modules.integrations.mail import ConnectionRef, MailGatewayPort
from contextops.modules.integrations.mail_access import current_connection
from contextops.shared.database import AuthorizationContext, UnitOfWork

from .contracts import ActionResponse, Compose, Decision, Edit, Filters, Page
from .jobs import schedule
from .proposals import (
    SCHEMAS,
    Draft,
    Intent,
    Operation,
    Reply,
    payload_hash,
    verify_reference,
)

PROJECTION = """
SELECT a.id,a.action_type,a.origin,a.status,a.execution_id,c.provider,
 CASE WHEN c.connection_version=a.connection_version THEN c.provider_email END AS sender_email,
 a.created_at,a.expires_at,a.completed_at,a.connection_id,a.connection_version,
 a.expires_at<=clock_timestamp() AS expired,
 jsonb_build_object('id',v.id,'version_number',v.version_number,'payload_hash',encode(v.payload_hash,'hex'),
 'payload',CASE WHEN :summary THEN v.payload-'body' ELSE v.payload END) AS current_version,
 CASE WHEN p.id IS NOT NULL THEN jsonb_build_object('id',p.id,'version_id',p.action_version_id,
 'decision',p.decision,'decided_at',p.decided_at,'valid_until',p.valid_until) END AS approval,
 CASE WHEN x.id IS NOT NULL THEN jsonb_build_object('provider_message_id',x.provider_message_id,
 'provider_thread_id',x.provider_thread_id,'provider_draft_id',x.provider_draft_id,
 'error_code',x.error_code,'completed_at',x.completed_at) END AS outcome
FROM actions.actions a JOIN actions.action_versions v ON v.id=a.current_version_id
JOIN integrations.connections c ON c.id=a.connection_id
LEFT JOIN actions.action_approvals p ON p.action_version_id=v.id
LEFT JOIN LATERAL (SELECT * FROM actions.action_attempts WHERE action_id=a.id
 ORDER BY attempt_number DESC LIMIT 1) x ON true
WHERE a.tenant_id=:t AND a.user_id=:u
"""


def conflict(code: str) -> NoReturn:
    raise AuthError(409, code, "Action state has changed. Refresh the action.")


@dataclass(frozen=True)
class Actions:
    uow: UnitOfWork
    actor: AuthContext
    digest: bytes
    key: bytes
    correlation: UUID
    mail: MailGatewayPort | None

    @property
    def owner(self) -> AuthorizationContext:
        return AuthorizationContext(self.actor.tenant_id, self.actor.user_id)

    @property
    def scope(self) -> dict[str, UUID]:
        return dict(t=self.actor.tenant_id, u=self.actor.user_id)

    @asynccontextmanager
    async def transaction(self, *, write: bool = False) -> AsyncIterator[AsyncSession]:
        async with self.uow.authenticated(self.owner) as db:
            if write:
                # Serialize same-owner creates, including retries, before the connection lock.
                if not await db.scalar(
                    text("""SELECT 1 FROM identity.users
                    WHERE tenant_id=:t AND id=:u AND status='ACTIVE' FOR UPDATE"""),
                    self.scope,
                ):
                    raise unauthenticated()
            if not await db.scalar(
                text("""SELECT 1 FROM identity.resolve_session(:digest)
                WHERE tenant_id=:t AND user_id=:u AND session_id=:s AND NOT must_change_password"""),
                dict(**self.scope, s=self.actor.session_id, digest=self.digest),
            ):
                raise unauthenticated()
            yield db

    async def row(self, db: AsyncSession, id: UUID, lock: bool = False) -> RowMapping:
        sql = PROJECTION + " AND a.id=:a" + (" FOR UPDATE OF a" if lock else "")
        row = (
            (await db.execute(text(sql), dict(**self.scope, a=id, summary=False)))
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise AuthError(404, "ACTION_NOT_FOUND", "Action not found.")
        return row

    async def detail(self, id: UUID) -> ActionResponse:
        async with self.transaction() as db:
            return ActionResponse.model_validate(await self.row(db, id))

    async def listing(self, filters: Filters) -> Page:
        codec = Cursor(
            self.key,
            self.actor.tenant_id,
            self.actor.user_id,
            "actions",
            filters.model_dump_json(exclude={"cursor"}),
        )
        sql = PROJECTION
        params: dict[str, object] = dict(
            **self.scope, summary=True, n=filters.limit + 1
        )
        for name in ("status", "action_type", "origin", "execution_id"):
            value = getattr(filters, name)
            if value is not None:
                sql += f" AND a.{name}=:{name}"
                params[name] = value
        if filters.cursor is not None:
            try:
                stamp, item = codec.decode(filters.cursor).split("|")
                params.update(stamp=datetime.fromisoformat(stamp), item=UUID(item))
            except ValueError:
                raise AuthError(400, "INVALID_CURSOR", "Invalid cursor.") from None
            sql += " AND (a.created_at,a.id)<(:stamp,:item)"
        async with self.transaction() as db:
            rows = (
                (
                    await db.execute(
                        text(sql + " ORDER BY a.created_at DESC,a.id DESC LIMIT :n"),
                        params,
                    )
                )
                .mappings()
                .all()
            )
        items = [ActionResponse.model_validate(r) for r in rows[: filters.limit]]
        more = len(rows) > filters.limit
        cursor = (
            codec.encode(f"{items[-1].created_at.isoformat()}|{items[-1].id}")
            if more
            else None
        )
        return Page(items=items, next_cursor=cursor, has_more=more)

    async def normalize(
        self, op: Operation, payload: dict[str, object], ref: ConnectionRef
    ) -> Intent:
        try:
            email = SCHEMAS[op].model_validate(payload, strict=True)
            intent = Intent(
                operation=op, content=email.model_dump_json(exclude_none=True)
            )
        except ValueError:
            raise AuthError(
                422, "INVALID_ACTION_PAYLOAD", "Invalid email content."
            ) from None
        if isinstance(email, (Draft, Reply)) and email.reply_to_message_id:
            if not self.mail:
                raise AuthError(503, "GMAIL_UNAVAILABLE", "Gmail unavailable.")
            try:
                message = await self.mail.get_message(
                    self.owner, email.reply_to_message_id, expected=ref
                )
                verify_reference(email, message)
            except (ValueError, AuthError) as exc:
                if isinstance(exc, AuthError) and exc.status != 404:
                    raise
                raise AuthError(
                    422, "INVALID_REPLY_REFERENCE", "Invalid reply reference."
                ) from None
        return intent

    async def connection(self, db: AsyncSession) -> ConnectionRef:
        row = (
            await db.execute(
                text("""SELECT id,connection_version,status FROM integrations.connections
            WHERE tenant_id=:t AND user_id=:u AND provider='GMAIL' FOR SHARE"""),
                self.scope,
            )
        ).one_or_none()
        if not row or row.status == "DISCONNECTED":
            conflict("GMAIL_CONNECTION_CHANGED")
        if row.status != "CONNECTED":
            conflict("GMAIL_REAUTH_REQUIRED")
        return ConnectionRef(row.id, row.connection_version)

    async def locked(
        self, db: AsyncSession, id: UUID, ref: ConnectionRef | None
    ) -> RowMapping:
        initial = await self.row(db, id)
        state = None
        if initial["execution_id"]:
            params = dict(**self.scope, e=initial["execution_id"])
            await db.execute(
                text("""SELECT c.id FROM agent.conversations c JOIN agent.executions e ON e.conversation_id=c.id
                WHERE e.id=:e AND e.tenant_id=:t AND e.user_id=:u FOR UPDATE OF c"""),
                params,
            )
            state = (
                await db.execute(
                    text("""SELECT status,cancel_requested_at FROM agent.executions
                WHERE id=:e AND tenant_id=:t AND user_id=:u FOR UPDATE"""),
                    params,
                )
            ).one_or_none()
        row = await self.row(db, id, True)
        if ref and ref != ConnectionRef(
            row["connection_id"], row["connection_version"]
        ):
            conflict("GMAIL_CONNECTION_CHANGED")
        if (
            row["execution_id"]
            and row["status"] == "AWAITING_APPROVAL"
            and (
                not state
                or state.status != "AWAITING_APPROVAL"
                or state.cancel_requested_at
            )
        ):
            conflict("ACTION_ALREADY_DECIDED")
        return row

    async def audit(
        self, db: AsyncSession, id: UUID, version: UUID, event: str
    ) -> None:
        await db.execute(
            text("""INSERT INTO audit.events(tenant_id,actor_user_id,actor_type,event_type,
            resource_type,resource_id,outcome,metadata,correlation_id)
            VALUES(:t,:u,'USER',:event,'action',:a,'SUCCESS',
            jsonb_build_object('version_id',CAST(:version AS uuid)),:correlation)"""),
            dict(
                **self.scope,
                a=id,
                version=version,
                event=event,
                correlation=self.correlation,
            ),
        )

    async def append(
        self,
        db: AsyncSession,
        id: UUID,
        version: UUID,
        number: int,
        intent: Intent,
        ref: ConnectionRef,
    ) -> ActionResponse:
        await db.execute(
            text("""INSERT INTO actions.action_versions
            (id,tenant_id,user_id,action_id,version_number,payload,payload_hash,created_by)
            VALUES(:version,:t,:u,:a,:n,CAST(:payload AS jsonb),:h,'USER')"""),
            dict(
                **self.scope,
                a=id,
                version=version,
                n=number,
                payload=intent.content,
                h=bytes.fromhex(intent.digest(ref)),
            ),
        )
        if number > 1:
            await db.execute(
                text("""UPDATE actions.actions SET current_version_id=:version,updated_at=now()
                WHERE id=:a"""),
                dict(a=id, version=version),
            )
        await self.audit(
            db, id, version, "action.proposed" if number == 1 else "action.edited"
        )
        return ActionResponse.model_validate(await self.row(db, id))

    async def create(self, body: Compose, key: UUID) -> ActionResponse:
        ref = await current_connection(self.uow, self.actor, self.digest)
        intent = await self.normalize(body.action_type, body.payload, ref)
        async with self.transaction(write=True) as db:
            if await self.connection(db) != ref:
                conflict("GMAIL_CONNECTION_CHANGED")
            # Always compare version one, even after subsequent edits.
            previous = (
                await db.execute(
                    text("""SELECT a.id,v.payload_hash FROM actions.actions a
                JOIN actions.action_versions v ON v.action_id=a.id AND v.version_number=1
                WHERE a.tenant_id=:t AND a.user_id=:u AND a.origin='MANUAL' AND a.idempotency_key=:key"""),
                    dict(**self.scope, key=key),
                )
            ).one_or_none()
            if previous:
                if previous.payload_hash != bytes.fromhex(intent.digest(ref)):
                    conflict("IDEMPOTENCY_CONFLICT")
                return ActionResponse.model_validate(await self.row(db, previous.id))
            id, version = uuid4(), uuid4()
            await db.execute(
                text("""INSERT INTO actions.actions(id,tenant_id,user_id,connection_id,
                connection_version,action_type,origin,status,current_version_id,idempotency_key,expires_at)
                VALUES(:a,:t,:u,:c,:v,:op,'MANUAL','AWAITING_APPROVAL',:version,:key,now()+interval '24 hours')"""),
                dict(
                    **self.scope,
                    a=id,
                    c=ref.id,
                    v=ref.version,
                    op=intent.operation,
                    version=version,
                    key=key,
                ),
            )
            return await self.append(db, id, version, 1, intent, ref)

    async def edit(self, id: UUID, body: Edit) -> ActionResponse:
        original = await self.detail(id)
        if original.status != "AWAITING_APPROVAL":
            conflict("ACTION_NOT_EDITABLE")
        ref = await current_connection(self.uow, self.actor, self.digest)
        intent = await self.normalize(original.action_type, body.payload, ref)
        async with self.transaction(write=True) as db:
            if await self.connection(db) != ref:
                conflict("GMAIL_CONNECTION_CHANGED")
            row = await self.locked(db, id, ref)
            current = ActionResponse.model_validate(row)
            if row["expired"]:
                conflict("ACTION_EXPIRED")
            if current.status != "AWAITING_APPROVAL":
                conflict("ACTION_NOT_EDITABLE")
            if current.current_version.id != body.expected_version_id:
                conflict("ACTION_VERSION_CONFLICT")
            return await self.append(
                db, id, uuid4(), current.current_version.version_number + 1, intent, ref
            )

    async def enqueue(self, db: AsyncSession, action: ActionResponse) -> None:
        if action.execution_id is None:
            await schedule(db, action.id, self.correlation)
            return
        resource = action.execution_id
        kind = "AGENT_RESUME"
        params = dict(
            **self.scope,
            job=uuid4(),
            resource=resource,
            kind=kind,
            aggregate="execution",
            queue="interactive",
            dedup=f"{kind}:{resource}",
            correlation=self.correlation,
        )
        await db.execute(
            text("""INSERT INTO infra.jobs(id,tenant_id,owner_user_id,job_type,
            resource_id,queue_name,deduplication_key,max_attempts,available_at,correlation_id)
            VALUES(:job,:t,:u,:kind,:resource,:queue,:dedup,2,now(),:correlation)"""),
            params,
        )
        await db.execute(
            text("""INSERT INTO infra.outbox_events(tenant_id,job_id,event_type,
            aggregate_type,aggregate_id,payload,available_at)
            VALUES(:t,:job,'job.requested',:aggregate,:resource,
            jsonb_build_object('schema_version',1,'job_id',CAST(:job AS uuid)),now())"""),
            params,
        )

    async def decide(
        self, id: UUID, body: Decision, decision: Literal["APPROVED", "REJECTED"]
    ) -> ActionResponse:
        async with self.transaction(write=True) as db:
            await self.row(db, id)
            ref = await self.connection(db)
            row = await self.locked(db, id, ref)
            action = ActionResponse.model_validate(row)
            version = action.current_version
            if version.id != body.version_id:
                conflict("ACTION_VERSION_CONFLICT")
            if (
                body.payload_hash != version.payload_hash
                or payload_hash(action.action_type, ref, version.payload)
                != body.payload_hash
            ):
                conflict("ACTION_PAYLOAD_HASH_MISMATCH")
            if action.approval:
                if action.approval.decision == decision:
                    return action
                conflict("ACTION_ALREADY_DECIDED")
            if row["expired"] or action.status == "EXPIRED":
                conflict("ACTION_EXPIRED")
            if action.status != "AWAITING_APPROVAL":
                conflict("ACTION_ALREADY_DECIDED")
            params = dict(
                **self.scope,
                a=id,
                version=version.id,
                h=bytes.fromhex(body.payload_hash),
                decision=decision,
                expiry=action.expires_at,
            )
            if not await db.scalar(
                text("""INSERT INTO actions.action_approvals
                (tenant_id,user_id,action_id,action_version_id,approved_by_user_id,decision,payload_hash,decided_at,valid_until)
                SELECT :t,:u,:a,:version,:u,:decision,:h,stamp,:expiry FROM (SELECT clock_timestamp() stamp) s
                WHERE stamp<:expiry RETURNING id"""),
                params,
            ):
                conflict("ACTION_EXPIRED")
            # V024 finalizes rejections in the same transaction as the decision.
            if decision == "APPROVED":
                await db.execute(
                    text(
                        "UPDATE actions.actions SET status='APPROVED',updated_at=now() WHERE id=:a"
                    ),
                    params,
                )
                await self.enqueue(db, action)
            elif not await db.scalar(
                text("SELECT agent.finish_rejected_action(:a)"), params
            ):
                conflict("ACTION_EXPIRED")
            await self.audit(db, id, version.id, "action." + decision.lower())
            return ActionResponse.model_validate(await self.row(db, id))

    async def cancel(self, id: UUID) -> ActionResponse:
        async with self.transaction(write=True) as db:
            action = ActionResponse.model_validate(await self.locked(db, id, None))
            if action.status == "CANCELLED":
                return action
            if action.status not in (
                "PROPOSED",
                "AWAITING_APPROVAL",
                "APPROVED",
            ) or await db.scalar(
                text("SELECT 1 FROM actions.action_attempts WHERE action_id=:a"),
                dict(a=id),
            ):
                conflict("ACTION_CANNOT_CANCEL")
            if action.execution_id:
                if not await db.scalar(
                    text("""SELECT agent.cancel_owned_work(conversation_id,id)
                    FROM agent.executions WHERE id=:e AND status IN ('AWAITING_APPROVAL','AWAITING_ACTION')"""),
                    dict(e=action.execution_id),
                ):
                    conflict("ACTION_CANNOT_CANCEL")
            else:
                await db.execute(
                    text("""UPDATE actions.actions SET status='CANCELLED',completed_at=now(),
                    updated_at=now() WHERE id=:a"""),
                    dict(a=id),
                )
            result = ActionResponse.model_validate(await self.row(db, id))
            if result.status != "CANCELLED":
                conflict("ACTION_CANNOT_CANCEL")
            await self.audit(db, id, action.current_version.id, "action.cancelled")
            return result

    async def reconcile(self, id: UUID) -> ActionResponse:
        async with self.transaction(write=True) as db:
            initial = await self.row(db, id)
            if initial["status"] != "UNCERTAIN":
                conflict("ACTION_RECONCILIATION_NOT_ALLOWED")
            ref = await self.connection(db)
            action = ActionResponse.model_validate(await self.locked(db, id, ref))
            if action.status != "UNCERTAIN" or not await db.scalar(
                text("""SELECT 1 FROM actions.action_attempts
                WHERE action_id=:a AND action_version_id=:v AND status='UNCERTAIN' AND dispatch_started_at IS NOT NULL"""),
                dict(a=id, v=action.current_version.id),
            ):
                conflict("ACTION_RECONCILIATION_NOT_ALLOWED")
            if await schedule(db, id, self.correlation, check=True):
                await self.audit(
                    db, id, action.current_version.id, "action.reconciliation_requested"
                )
            return action
