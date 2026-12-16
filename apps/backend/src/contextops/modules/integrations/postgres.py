from datetime import datetime
from hashlib import sha256
from uuid import UUID, uuid4

from sqlalchemy import text

from contextops.modules.actions.invalidation import cancel_undispatched
from contextops.modules.identity.auth import AuthContext
from contextops.shared.database import AuthorizationContext, UnitOfWork

from .crypto import Cipher, binding
from .google import SCOPES, Grant
from .lifecycle import audit


class GmailStore:
    def __init__(self, uow: UnitOfWork, cipher: Cipher, auth: AuthContext):
        self.uow = uow
        self.cipher = cipher
        self.owner = AuthorizationContext(auth.tenant_id, auth.user_id)
        self.params = {
            "tenant": auth.tenant_id,
            "employee": auth.user_id,
            "session": auth.session_id,
        }

    def verifier_binding(self, row_id: UUID, digest: bytes) -> bytes:
        return (
            binding(self.owner, row_id, "pkce") + self.params["session"].bytes + digest
        )

    async def begin(self, state: str, verifier: str) -> datetime:
        digest = sha256(state.encode()).digest()
        row_id = uuid4()
        async with self.uow.authenticated(self.owner) as db:
            current = (
                await db.execute(
                    text("""
                SELECT id,connection_version FROM integrations.connections
                WHERE tenant_id=:tenant AND user_id=:employee AND provider='GMAIL'
            """),
                    self.params,
                )
            ).first()
            connection, version = current if current else (uuid4(), 0)
            data, nonce = self.cipher.seal(
                f"{connection}:{version}:{verifier}",
                self.verifier_binding(row_id, digest),
            )
            expiry: datetime = (
                await db.execute(
                    text("""
                INSERT INTO integrations.oauth_states(id,tenant_id,user_id,session_id,provider,state_hash,
                encrypted_code_verifier,code_verifier_nonce,encryption_key_version,expires_at)
                VALUES(:id,:tenant,:employee,:session,'GMAIL',:digest,:data,:nonce,1,now()+interval '10 minutes')
                RETURNING expires_at
            """),
                    dict(self.params, id=row_id, digest=digest, data=data, nonce=nonce),
                )
            ).scalar_one()
            return expiry

    async def consume(self, state: str) -> tuple[UUID, int, str]:
        digest = sha256(state.encode()).digest()
        async with self.uow.authenticated(self.owner) as db:
            row = (
                await db.execute(
                    text("""
                UPDATE integrations.oauth_states SET consumed_at=statement_timestamp()
                WHERE tenant_id=:tenant AND user_id=:employee AND session_id=:session AND provider='GMAIL'
                AND state_hash=:digest AND consumed_at IS NULL AND expires_at>statement_timestamp()
                AND encryption_key_version=1
                RETURNING id,encrypted_code_verifier,code_verifier_nonce
            """),
                    dict(self.params, digest=digest),
                )
            ).first()
        if row is None:
            raise ValueError("Invalid state")
        connection, version, verifier = self.cipher.open(
            row[1], row[2], self.verifier_binding(row[0], digest)
        ).split(":")
        return UUID(connection), int(version), verifier

    async def save(
        self, connection: UUID, version: int, grant: Grant, state: str
    ) -> None:
        access, an = self.cipher.seal(
            grant.access, binding(self.owner, connection, "access")
        )
        refresh, rn = self.cipher.seal(
            grant.refresh, binding(self.owner, connection, "refresh")
        )
        params = dict(
            self.params,
            id=connection,
            version=version,
            email=grant.email,
            scopes=list(SCOPES),
            access=access,
            an=an,
            refresh=refresh,
            rn=rn,
            expires=grant.expires,
            digest=sha256(state.encode()).digest(),
        )
        async with self.uow.authenticated(self.owner) as db:
            if not await db.scalar(
                text("""
                SELECT id FROM identity.sessions WHERE tenant_id=:tenant AND user_id=:employee
                AND id=:session AND revoked_at IS NULL AND expires_at>now()
                AND last_seen_at>now()-interval '2 hours' AND :expires>now() FOR SHARE
            """),
                params,
            ):
                raise ValueError("Expired authorization")
            if not await db.scalar(
                text("""
                SELECT id FROM integrations.oauth_states WHERE state_hash=:digest
                  AND tenant_id=:tenant AND user_id=:employee AND session_id=:session
                  AND consumed_at IS NOT NULL FOR SHARE
            """),
                params,
            ):
                raise ValueError("Authorization invalidated")
            # A first connection races on the unique owner key. Reconnects must
            # still match the exact row and generation observed at initiation.
            statement = (
                """
                INSERT INTO integrations.connections(id,tenant_id,user_id,provider,provider_account_id,
                    provider_email,status,granted_scopes,connected_at)
                VALUES(:id,:tenant,:employee,'GMAIL',:email,:email,'CONNECTED',:scopes,now())
                ON CONFLICT (tenant_id,user_id,provider) DO NOTHING RETURNING id
            """
                if version == 0
                else """
                UPDATE integrations.connections SET provider_account_id=:email,provider_email=:email,
                    status='CONNECTED',granted_scopes=:scopes,connected_at=now(),disconnected_at=NULL,
                    last_success_at=NULL,last_error_code=NULL,updated_at=now(),connection_version=connection_version+1
                WHERE tenant_id=:tenant AND user_id=:employee AND id=:id AND connection_version=:version
                RETURNING id
            """
            )
            if not await db.scalar(text(statement), params):
                raise ValueError("Stale authorization")
            if version:
                await cancel_undispatched(db, connection)
            await audit(
                db, connection, "gmail.reconnected" if version else "gmail.connected"
            )
            await db.execute(
                text("""
                INSERT INTO integrations.credentials AS c(connection_id,tenant_id,user_id,
                    encrypted_access_token,access_token_nonce,encrypted_refresh_token,refresh_token_nonce,
                    access_token_expires_at,encryption_key_version)
                VALUES(:id,:tenant,:employee,:access,:an,:refresh,:rn,:expires,1)
                ON CONFLICT(connection_id) DO UPDATE SET encrypted_access_token=:access,
                    access_token_nonce=:an,encrypted_refresh_token=:refresh,refresh_token_nonce=:rn,
                    access_token_expires_at=:expires,encryption_key_version=1,
                    credential_version=c.credential_version+1,last_refreshed_at=NULL,updated_at=now()
            """),
                params,
            )
