from base64 import urlsafe_b64encode
from datetime import datetime
from hashlib import sha256
from secrets import token_urlsafe
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from contextops.modules.identity.auth import AuthContext, AuthError
from contextops.modules.identity.auth_api import (
    AuthRoute,
    require_auth,
    require_csrf_header,
)
from contextops.shared.config import Settings
from contextops.shared.database import UnitOfWork

from .crypto import Cipher
from .google import Google
from .postgres import GmailStore


class Gmail:
    def __init__(self, settings: Settings, uow: UnitOfWork, http: httpx.AsyncClient):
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
    prefix="/api/v1/integrations/gmail", route_class=AuthRoute, tags=["integrations"]
)


@router.post("/connect", dependencies=[Depends(require_csrf_header)])
async def connect(auth: Identity, gmail: Service) -> Authorization:
    state, verifier = token_urlsafe(32), token_urlsafe(64)
    challenge = (
        urlsafe_b64encode(sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    )
    expiry = await GmailStore(gmail.uow, gmail.cipher, auth).begin(state, verifier)
    return Authorization(
        authorization_url=gmail.google.authorize(state, challenge), expires_at=expiry
    )


@router.get("/callback", status_code=303, response_class=RedirectResponse)
async def callback(
    request: Request, auth: Identity, gmail: Service
) -> RedirectResponse:
    result = "failed"
    query = request.query_params
    store = GmailStore(gmail.uow, gmail.cipher, auth)
    try:
        (state,) = query.getlist("state")
        connection, version, verifier = await store.consume(state)
        if "error" not in query:
            (code,) = query.getlist("code")
            if code.strip() and len(code) <= 4096:
                grant = await gmail.google.exchange(code, verifier)
                await store.save(connection, version, grant)
                result = "connected"
    except Exception:
        # Never serialize provider, crypto or database exceptions into a redirect.
        result = "failed"
    return RedirectResponse(
        gmail.target + result,
        status_code=303,
        headers={"Referrer-Policy": "no-referrer"},
    )
