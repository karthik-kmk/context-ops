import asyncio
from base64 import b64encode, urlsafe_b64encode
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from secrets import token_bytes, token_urlsafe
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import text
from test_auth_api import ORIGIN, csrf_headers, login, seed_user
from test_database import EMPLOYEE_B, database
from test_database import pytestmark as database_mark

from contextops.bootstrap.api import create_app
from contextops.modules.integrations.crypto import Cipher, binding
from contextops.modules.integrations.google import SCOPES
from contextops.shared.config import Settings
from contextops.shared.database import AuthorizationContext

pytestmark = database_mark
BASE = "/api/v1/integrations/gmail"
CALLBACK = ORIGIN + BASE + "/callback"


def test_flow(monkeypatch: pytest.MonkeyPatch) -> None:
    key = b64encode(token_bytes(32)).decode()
    settings = Settings(
        auth_tenant_slug="security-a",
        auth_csrf_secret=SecretStr(token_urlsafe(48)),
        auth_allowed_origins=[ORIGIN],
        gmail_client_id="synthetic",
        gmail_client_secret=SecretStr("synthetic"),
        gmail_master_key=SecretStr(key),
        gmail_redirect_uri=CALLBACK,
    )
    challenges: set[str] = set()
    calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        if request.method == "POST":
            assert str(request.url) == "https://oauth2.googleapis.com/token"
            form = parse_qs(request.content.decode())
            assert form["redirect_uri"] == [CALLBACK]
            assert (
                urlsafe_b64encode(sha256(form["code_verifier"][0].encode()).digest())
                .decode()
                .rstrip("=")
                in challenges
            )
            if form["code"] == ["bad"]:
                return httpx.Response(401, text="sensitive")
            if form["code"] == ["revoke"]:
                async with database() as uow, uow.authenticated(owner) as db:
                    await db.execute(
                        text(
                            "UPDATE identity.sessions SET revoked_at=now() WHERE user_id=:user_id"
                        ),
                        {"user_id": owner.user_id},
                    )
            return httpx.Response(
                200,
                json=dict(
                    access_token="fake-access",
                    refresh_token="fake-refresh",
                    expires_in=3600,
                    scope=" ".join(SCOPES),
                    token_type="Bearer",
                ),
            )
        assert request.headers["authorization"] == "Bearer fake-access"
        assert (
            str(request.url) == "https://gmail.googleapis.com/gmail/v1/users/me/profile"
        )
        return httpx.Response(200, json={"emailAddress": "verified@example.invalid"})

    def client() -> TestClient:
        return TestClient(
            create_app(settings, gmail_transport=httpx.MockTransport(handler)),
            base_url=ORIGIN,
            client=("198.51.100.10", 50000),
        )

    user = seed_user()
    owner = AuthorizationContext(user.tenant_id, user.id)

    async def inspect(version: int) -> None:
        async with database() as uow:
            async with uow.authenticated(owner) as db:
                row = (
                    await db.execute(
                        text("""SELECT c.id,c.provider_email,c.connection_version,k.*
                    FROM integrations.connections c JOIN integrations.credentials k ON c.id=k.connection_id""")
                    )
                ).one()
                assert row.connection_version == row.credential_version == version
                assert row.provider_email == "verified@example.invalid"
                for kind in ("access", "refresh"):
                    data = getattr(row, "encrypted_" + kind + "_token")
                    nonce = getattr(row, kind + "_token_nonce")
                    assert b"fake" not in data
                    assert (
                        Cipher(key).open(data, nonce, binding(owner, row.id, kind))
                        == "fake-" + kind
                    )
            async with uow.authenticated(EMPLOYEE_B) as db:
                assert not await db.scalar(
                    text(
                        "SELECT connection_id FROM integrations.credentials WHERE connection_id=:id"
                    ),
                    {"id": row.id},
                )

    with client() as first, client() as second:
        login(first, user.email)
        login(second, user.email)
        headers = csrf_headers(first)
        assert first.post(BASE + "/connect").status_code == 403
        assert (
            first.post(BASE + "/connect", headers={"Origin": ORIGIN}).status_code == 403
        )

        def begin() -> str:
            response = first.post(BASE + "/connect", headers=headers)
            assert response.status_code == 200, response.text
            query = parse_qs(urlsplit(response.json()["authorization_url"]).query)
            assert query["scope"] == [" ".join(SCOPES)] and query["access_type"] == [
                "offline"
            ]
            assert query["code_challenge_method"] == ["S256"]
            challenges.add(query["code_challenge"][0])
            return query["state"][0]

        def finish(state: str, browser: TestClient = first, code: str = "ok") -> str:
            params = {"state": state, "code": code, "email": "forged@example.invalid"}
            if code == "deny":
                params["error"] = "access_denied"
            response = browser.get(
                BASE + "/callback", params=params, follow_redirects=False
            )
            assert response.status_code == 303, response.text
            target = response.headers["location"]
            assert target in [
                ORIGIN + "/integrations?provider=gmail&result=" + result
                for result in ("connected", "failed")
            ]
            return target.split("=")[-1]

        denied = begin()
        assert finish(denied, code="deny") == finish(denied) == "failed"
        state, stale = begin(), begin()
        assert finish(state, second) == "failed" and not calls

        async def expire(raw: str) -> None:
            async with database() as uow, uow.authenticated(owner) as db:
                await db.execute(
                    text("""WITH original AS (
                    DELETE FROM integrations.oauth_states WHERE state_hash=:digest RETURNING *)
                    INSERT INTO integrations.oauth_states(id,tenant_id,user_id,session_id,provider,state_hash,
                    encrypted_code_verifier,code_verifier_nonce,encryption_key_version,created_at,expires_at)
                    SELECT id,tenant_id,user_id,session_id,provider,state_hash,encrypted_code_verifier,code_verifier_nonce,1,
                    now()-interval '11 minutes',now()-interval '1 minute' FROM original"""),
                    {"digest": sha256(raw.encode()).digest()},
                )

        expired = begin()
        asyncio.run(expire(expired))
        assert finish(expired) == "failed" and not calls
        with ThreadPoolExecutor(2) as pool:
            assert sorted(pool.map(finish, [state, state])) == ["connected", "failed"]
        assert calls == ["POST", "GET"]
        assert finish(stale) == "failed"
        assert finish(begin(), code="bad") == "failed"
        asyncio.run(inspect(1))
        original = Cipher.seal

        def broken(self: Cipher, value: str, aad: bytes) -> tuple[bytes, bytes]:
            data, nonce = original(self, value, aad)
            return data, b"" if value == "fake-refresh" else nonce

        with monkeypatch.context() as patch:
            patch.setattr(Cipher, "seal", broken)
            assert finish(begin()) == "failed"
        asyncio.run(inspect(1))
        with ThreadPoolExecutor(2) as pool:
            assert sorted(pool.map(finish, [begin(), begin()])) == [
                "connected",
                "failed",
            ]
        asyncio.run(inspect(2))
        assert finish(begin(), code="revoke") == "failed"
        asyncio.run(inspect(2))
