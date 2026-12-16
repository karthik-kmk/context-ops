from base64 import urlsafe_b64encode
from datetime import datetime
from hashlib import sha256
from secrets import token_urlsafe
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from redis.asyncio import Redis

from contextops.modules.identity.auth import AuthContext, AuthError
from contextops.modules.identity.auth_api import (
    AuthRoute,
    require_auth,
    require_csrf_header,
)
from contextops.modules.identity.auth_security import (
    ValkeyEmployeeLimiter,
    ValkeyUserLimiter,
)
from contextops.shared.config import Settings
from contextops.shared.database import AuthorizationContext, UnitOfWork

from .crypto import Cipher
from .gmail import GmailGateway
from .google import Google
from .lifecycle import Connection, disconnect, serialize, status
from .mail import MailGatewayPort
from .mcp_client import MailClient
from .postgres import GmailStore
from .tokens import TokenProvider


class Gmail:
    def __init__(
        self,
        settings: Settings,
        uow: UnitOfWork,
        http: httpx.AsyncClient,
        valkey: Redis | None,
        key: bytes,
    ):
        if not (
            settings.gmail_master_key
            and settings.gmail_client_id
            and settings.gmail_client_secret
            and settings.gmail_redirect_uri
        ):
            raise ValueError("Incomplete Gmail configuration")
        self.cipher = Cipher(settings.gmail_master_key.get_secret_value())
        self.google = Google(
            settings.gmail_client_id,
            settings.gmail_client_secret.get_secret_value(),
            settings.gmail_redirect_uri,
            http,
        )
        self.target = (
            settings.auth_allowed_origins[0] + "/integrations?provider=gmail&result="
        )
        self.uow = uow
        self.valkey = valkey
        self.tokens = TokenProvider(uow, self.cipher, self.google, valkey)
        self.mail: MailGatewayPort = GmailGateway(http, self.tokens)
        self.agent_mail: MailClient | None = None
        self.general = ValkeyEmployeeLimiter(valkey, key)
        self.limiter = ValkeyUserLimiter(
            valkey,
            key,
            namespace="gmail",
            limit=60,
            unavailable_code="GMAIL_UNAVAILABLE",
            unavailable_detail="Gmail is temporarily unavailable.",
        )


def configured(request: Request) -> Gmail:
    gmail: Gmail | None = request.state.gmail
    if gmail is None:
        raise AuthError(503, "GMAIL_UNAVAILABLE", "Gmail is unavailable.")
    return gmail


class Authorization(BaseModel):
    authorization_url: str
    expires_at: datetime


Identity = Annotated[AuthContext, Depends(require_auth)]
Service = Annotated[Gmail, Depends(configured)]
router = APIRouter(
    prefix="/api/v1/integrations", route_class=AuthRoute, tags=["integrations"]
)


@router.get("")
async def connections(auth: Identity, gmail: Service) -> dict[str, list[Connection]]:
    await gmail.limiter.check(auth.tenant_id, auth.user_id)
    return {
        "items": [
            await status(gmail.uow, AuthorizationContext(auth.tenant_id, auth.user_id))
        ]
    }


@router.delete("/gmail", status_code=204, dependencies=[Depends(require_csrf_header)])
async def remove(auth: Identity, gmail: Service) -> Response:
    await gmail.limiter.check(auth.tenant_id, auth.user_id)
    owner = AuthorizationContext(auth.tenant_id, auth.user_id)
    async with serialize(gmail.valkey, owner, "lifecycle") as lease:
        await disconnect(gmail.uow, owner, gmail.cipher, gmail.google, lease)
    return Response(status_code=204)


@router.post("/gmail/connect", dependencies=[Depends(require_csrf_header)])
async def connect(auth: Identity, gmail: Service) -> Authorization:
    await gmail.limiter.check(auth.tenant_id, auth.user_id)
    state, verifier = token_urlsafe(32), token_urlsafe(64)
    challenge = (
        urlsafe_b64encode(sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    )
    store = GmailStore(gmail.uow, gmail.cipher, auth)
    async with serialize(gmail.valkey, store.owner, "lifecycle"):
        expiry = await store.begin(state, verifier)
    return Authorization(
        authorization_url=gmail.google.authorize(state, challenge), expires_at=expiry
    )


@router.get("/gmail/callback", status_code=303, response_class=RedirectResponse)
async def callback(
    request: Request, auth: Identity, gmail: Service
) -> RedirectResponse:
    result = "failed"
    query = request.query_params
    store = GmailStore(gmail.uow, gmail.cipher, auth)
    try:
        (state,) = query.getlist("state")
        async with serialize(gmail.valkey, store.owner, "lifecycle") as lease:
            connection, version, verifier = await store.consume(state)
            if "error" not in query:
                (code,) = query.getlist("code")
                if code.strip() and len(code) <= 4096:
                    grant = await gmail.google.exchange(code, verifier)
                    await lease.reacquire()
                    await store.save(connection, version, grant, state)
                    result = "connected"
    except Exception:
        # Never serialize provider, crypto or database exceptions into a redirect.
        result = "failed"
    return RedirectResponse(
        gmail.target + result,
        status_code=303,
        headers={"Referrer-Policy": "no-referrer"},
    )
