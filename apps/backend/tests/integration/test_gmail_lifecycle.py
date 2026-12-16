import asyncio
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from secrets import token_bytes, token_urlsafe
from threading import Event
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import text
from test_auth_api import ORIGIN, csrf_headers, login, seed_user
from test_database import database
from test_database import pytestmark as database_mark
from test_gmail_oauth import BASE, CALLBACK

from contextops.bootstrap.api import create_app
from contextops.modules.identity.auth import AuthError
from contextops.modules.integrations.google import SCOPES
from contextops.shared.config import Settings
from contextops.shared.database import AuthorizationContext

pytestmark = database_mark
INDEX = "/api/v1/integrations"


class Provider:
    def __init__(self) -> None:
        self.mode = "rotate"
        self.refreshes: list[str] = []
        self.revoked: list[str] = []
        self.started = Event()
        self.release = Event()

    async def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/messages/m1"):
            if self.mode == "hold-mail":
                self.started.set()
                await asyncio.to_thread(self.release.wait, 5)
            if self.mode == "revoked" or (
                self.mode == "unauthorized"
                and request.headers["authorization"] == "Bearer secret-access"
            ):
                return httpx.Response(401, text="private")
            return httpx.Response(
                200,
                json={
                    "id": "m1",
                    "threadId": "t1",
                    "internalDate": "1000",
                    "payload": {"body": {"data": "aGVsbG8"}},
                },
            )
        if request.method == "GET":
            return httpx.Response(200, json={"emailAddress": "owner@example.invalid"})
        data = parse_qs(request.content.decode())
        if request.url.path == "/revoke":
            self.revoked.append(data["token"][0])
            if self.mode == "block-revoke":
                self.started.set()
                await asyncio.to_thread(self.release.wait, 4)
            return httpx.Response(503, text="private")
        result = dict(
            access_token="secret-access",
            token_type="Bearer",
            expires_in=3600,
            scope=" ".join(SCOPES),
        )
        if data["grant_type"] == ["authorization_code"]:
            result["refresh_token"] = "secret-refresh"
        else:
            self.refreshes.append(data["refresh_token"][0])
            if self.mode == "invalid":
                return httpx.Response(
                    400, json={"error": "invalid_grant", "error_description": "private"}
                )
            if self.mode == "transient":
                return httpx.Response(503, text="private")
            if self.mode == "block":
                self.started.set()
                await asyncio.to_thread(self.release.wait, 4)
            if self.mode == "rotate":
                result["refresh_token"] = "secret-rotated"
            result["access_token"] = "secret-new"
            await asyncio.sleep(0.05)
        return httpx.Response(200, json=result)


def test_lifecycle() -> None:
    fake = Provider()
    settings = Settings(
        auth_tenant_slug="security-a",
        auth_csrf_secret=SecretStr(token_urlsafe(48)),
        auth_allowed_origins=[ORIGIN],
        gmail_client_id="synthetic",
        gmail_client_secret=SecretStr("synthetic"),
        gmail_master_key=SecretStr(b64encode(token_bytes(32)).decode()),
        gmail_redirect_uri=CALLBACK,
    )
    user = seed_user()
    other = seed_user()
    owner = AuthorizationContext(user.tenant_id, user.id)
    app = create_app(settings, gmail_transport=httpx.MockTransport(fake.handle))

    async def expire(seconds: int = 30) -> None:
        async with database() as uow, uow.authenticated(owner) as db:
            await db.execute(
                text("""UPDATE integrations.credentials SET access_token_expires_at=now()+make_interval(secs=>:seconds)
            WHERE user_id=:employee"""),
                dict(seconds=seconds, employee=user.id),
            )

    async def actions(seed: bool) -> None:
        async with database() as uow, uow.authenticated(owner) as db:
            if not seed:
                assert sorted(
                    (await db.scalars(text("SELECT status FROM actions.actions"))).all()
                ) == ["CANCELLED", "SUCCEEDED", "UNCERTAIN"]
                assert not await db.scalar(
                    text("SELECT count(*) FROM integrations.credentials")
                )
                assert not await db.scalar(
                    text("SELECT count(*) FROM integrations.oauth_states")
                )
                return
            for state in ["APPROVED", "SUCCEEDED", "UNCERTAIN"]:
                params = dict(action=uuid4(), version=uuid4(), state=state)
                await db.execute(
                    text("""INSERT INTO actions.actions(id,tenant_id,user_id,connection_id,connection_version,
                    action_type,origin,status,current_version_id,idempotency_key,expires_at)
                    SELECT :action,tenant_id,user_id,id,connection_version,'SEND_EMAIL','MANUAL',:state,:version,
                    gen_random_uuid(),now()+interval '1 day' FROM integrations.connections"""),
                    params,
                )
                await db.execute(
                    text("""INSERT INTO actions.action_versions(id,tenant_id,user_id,action_id,version_number,
                    payload,payload_hash,created_by) SELECT :version,tenant_id,user_id,:action,1,'{}',decode(repeat('00',32),'hex'),'USER'
                    FROM integrations.connections"""),
                    params,
                )

    with TestClient(app, base_url=ORIGIN, client=("198.51.100.51", 50000)) as client:
        login(client, user.email)
        headers = csrf_headers(client)
        service = client.app_state["gmail"]
        assert client.portal

        def token() -> str:
            return client.portal.call(
                service.tokens.access, owner
            ).token.get_secret_value()

        def check(expected: str) -> None:
            response = client.get(INDEX)
            assert response.status_code == 200 and "secret-" not in response.text
            (item,) = response.json()["items"]
            assert item["status"] == expected
            assert set(item) == {
                "provider",
                "status",
                "provider_email",
                "granted_scopes",
                "connection_id",
                "last_success_at",
                "connected_at",
                "last_error_code",
            }

        def begin() -> str:
            result = client.post(BASE + "/connect", headers=headers)
            return parse_qs(urlsplit(result.json()["authorization_url"]).query)[
                "state"
            ][0]

        def callback(state: str, expected: str = "connected") -> None:
            response = client.get(
                CALLBACK,
                params={"state": state, "code": "synthetic"},
                follow_redirects=False,
            )
            assert response.headers["location"].endswith("result=" + expected)

        def remove() -> None:
            response = client.delete(BASE, headers=headers)
            assert response.status_code == 204 and not response.content

        check("NOT_CONNECTED")
        abandoned = begin()
        remove()
        callback(abandoned, "failed")
        check("NOT_CONNECTED")
        callback(begin())
        check("CONNECTED")
        assert token() == "secret-access" and not fake.refreshes
        with TestClient(
            create_app(settings, gmail_transport=httpx.MockTransport(fake.handle)),
            base_url=ORIGIN,
            client=("198.51.100.52", 50000),
        ) as second:
            login(second, other.email)
            assert second.get(INDEX).json()["items"][0]["status"] == "NOT_CONNECTED"
            assert second.delete(BASE, headers=csrf_headers(second)).status_code == 204
        asyncio.run(expire())
        with ThreadPoolExecutor(4) as pool:
            assert list(pool.map(lambda _: token(), range(4))) == ["secret-new"] * 4
        assert fake.refreshes == ["secret-refresh"]
        for mode in ("omit", "transient", "invalid"):
            asyncio.run(expire(-1))
            fake.mode = mode
            if mode == "omit":
                assert token() == "secret-new"
            else:
                with pytest.raises(AuthError) as error:
                    token()
                assert error.value.code == (
                    "GMAIL_UNAVAILABLE"
                    if mode == "transient"
                    else "GMAIL_REAUTH_REQUIRED"
                )
                assert "private" not in str(error.value)
            assert fake.refreshes[-1] == "secret-rotated"
            check("REAUTH_REQUIRED" if mode == "invalid" else "CONNECTED")
        callback(begin())
        # A late refresh for a previous generation must not overwrite a reconnect.
        asyncio.run(expire())
        fake.mode = "block"
        with ThreadPoolExecutor(1) as pool:
            obsolete = pool.submit(token)
            assert fake.started.wait(3)
            callback(begin())
            fake.release.set()
            with pytest.raises(AuthError):
                obsolete.result()
        assert token() == "secret-access"
        fake.started.clear()
        fake.release.clear()
        asyncio.run(actions(True))
        pending = begin()
        assert client.delete(BASE, headers={"Origin": ORIGIN}).status_code == 403
        asyncio.run(expire())
        fake.mode = "block"
        with ThreadPoolExecutor(2) as pool:
            delayed = pool.submit(token)
            assert fake.started.wait(3)
            remove()
            fake.release.set()
            with pytest.raises(AuthError):
                delayed.result()
        remove()
        assert fake.revoked == ["secret-refresh"]
        callback(pending, "failed")
        check("DISCONNECTED")
        asyncio.run(actions(False))
        with pytest.raises(AuthError) as error:
            token()
        assert error.value.code == "GMAIL_NOT_CONNECTED"
        callback(begin())
        fake.mode = "block-revoke"
        fake.started.clear()
        fake.release.clear()
        with ThreadPoolExecutor(2) as pool:
            deleting = pool.submit(remove)
            assert fake.started.wait(3)
            check("DISCONNECTED")
            connecting = pool.submit(begin)
            with pytest.raises(TimeoutError):
                connecting.result(timeout=0.2)
            fake.release.set()
            deleting.result()
            callback(connecting.result())
        check("CONNECTED")

        def read(context: AuthorizationContext = owner) -> str:
            return client.portal.call(service.mail.get_message, context, "m1").body_text

        with pytest.raises(AuthError) as missing:
            read(AuthorizationContext(other.tenant_id, other.id))
        assert missing.value.code == "GMAIL_NOT_CONNECTED"
        fake.mode = "unauthorized"
        count = len(fake.refreshes)
        assert read() == "hello" and len(fake.refreshes) == count + 1
        assert read() == "hello" and len(fake.refreshes) == count + 1
        for replace in (True, False):
            fake.mode = "hold-mail"
            fake.started.clear()
            fake.release.clear()
            with ThreadPoolExecutor(1) as pool:
                stale = pool.submit(read)
                assert fake.started.wait(3)
                if replace:
                    callback(begin())
                else:
                    remove()
                fake.release.set()
                with pytest.raises(AuthError) as rejected:
                    stale.result()
                assert rejected.value.code == (
                    "GMAIL_REAUTH_REQUIRED" if replace else "GMAIL_NOT_CONNECTED"
                )
        callback(begin())
        fake.mode = "revoked"
        with pytest.raises(AuthError) as revoked:
            read()
        assert revoked.value.code == "GMAIL_REAUTH_REQUIRED"
        check("REAUTH_REQUIRED")
