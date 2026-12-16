"""Run with uv run --project apps/backend python -m pytest tests/integration/test_mcp_reads.py."""

import asyncio
import base64
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import httpx
import pytest
from contextops.modules.identity.auth import AuthError
from contextops.modules.integrations.grants import GrantIssuer
from contextops.modules.integrations.mcp_client import MailClient
from contextops.modules.integrations.tokens import Access
from contextops.shared.database import AuthorizationContext
from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from pydantic import SecretStr

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps/gmail-mcp"))
from grants import ReadGrant, Verifier  # noqa: E402
from server import Discovery  # noqa: E402


class Ledger:
    def __init__(self) -> None:
        self.seen: set[UUID] = set()

    async def consume(self, grant: ReadGrant) -> None:
        if grant.jti in self.seen:
            raise PermissionError
        self.seen.add(grant.jti)


def raw(mid: str) -> dict[str, object]:
    return dict(
        id=mid,
        threadId="t~1",
        internalDate="1000",
        labelIds=["UNREAD"],
        payload=dict(
            mimeType="text/plain",
            headers=[dict(name="Subject", value="Fixture")],
            body=dict(data=base64.urlsafe_b64encode(b"x" * 65537).decode()),
        ),
    )


class Fixture:
    def __init__(self) -> None:
        self.owner = AuthorizationContext(uuid4(), uuid4())
        self.execution = uuid4()
        self.ledger = Ledger()
        self.requests: list[str] = []
        self.access = Access(uuid4(), 2, SecretStr("first"), 1)
        self.tokens = AsyncMock()
        self.tokens.access.return_value = self.access
        key = generate_private_key(65537, 2048)
        self.db = AsyncMock()
        self.db.scalar.return_value = 1
        uow = MagicMock()
        uow.authenticated.return_value.__aenter__.return_value = self.db
        self.issuer = GrantIssuer(uow, key)
        verifier = Verifier(
            key.public_key().public_bytes(
                Encoding.PEM, PublicFormat.SubjectPublicKeyInfo
            ),
            self.ledger,
        )
        self.reject = False
        self.slow = False
        self.app = Discovery("d" * 40, verifier, httpx.MockTransport(self.provider))
        self.client = MailClient(
            httpx.ASGITransport(app=self.app),
            SecretStr("d" * 40),
            self.issuer,
            self.tokens,
        )
        self.gateway = self.client.for_execution(self.owner, self.execution)

    async def provider(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "gmail.googleapis.com" and self.ledger.seen
        self.requests.append(request.headers["Authorization"])
        if self.slow:
            await asyncio.sleep(10)
        if self.reject and self.requests[-1] == "Bearer first":
            return httpx.Response(401)
        if request.url.path.endswith("/messages"):
            assert request.url.params["pageToken"] == "opaque+/="
            return httpx.Response(
                200,
                json=dict(
                    messages=[dict(id="m_1", threadId="t~1")], nextPageToken="next+"
                ),
            )
        if "/threads/" in request.url.path:
            return httpx.Response(
                200, json=dict(id="t~1", messages=[raw("m_1"), raw("m_2")])
            )
        return httpx.Response(200, json=raw("m_1"))


def test_sdk_reads() -> None:
    async def run() -> None:
        f = Fixture()
        async with f.app.app.router.lifespan_context(f.app.app):
            page = await f.gateway.list_messages(
                f.owner, query="from:fixture", page_token="opaque+/="
            )
            assert page.next_cursor == "next+" and page.items[0].id == "m_1"
            mail = await f.gateway.get_message(f.owner, "m_1")
            assert (
                mail.body_truncated
                and mail.body_text == "x" * 65536
                and mail.body_html is None
            )
            thread = await f.gateway.get_thread(f.owner, "t~1", limit=1)
            assert thread.next_cursor == "m_2" and thread.truncated
            prior = await f.gateway.get_thread(
                f.owner, "t~1", limit=1, before=thread.next_cursor
            )
            assert prior.messages[0].id == "m_1" and prior.next_cursor is None
            assert len(f.ledger.seen) == 4

    asyncio.run(run())


def test_binding_and_replay() -> None:
    async def run() -> None:
        f = Fixture()
        args: dict[str, str | int | None] = {"message_id": "m_1"}
        grant = await f.issuer.issue(f.owner, f.access, "get_email", args, f.execution)
        async with f.app.app.router.lifespan_context(f.app.app):
            async with httpx.AsyncClient(transport=f.client.pool) as http:

                async def call(
                    mid: str = "m_1", token: str = "first", operation: str = "get_email"
                ) -> bool:
                    body = dict(
                        jsonrpc="2.0",
                        id=1,
                        method="tools/call",
                        params=dict(
                            name=operation,
                            arguments={"message_id": mid}
                            if operation == "get_email"
                            else {"query": "test"},
                        ),
                    )
                    response = await http.post(
                        "http://gmail-mcp:8000/mcp",
                        json=body,
                        headers={
                            "Accept": "application/json, text/event-stream",
                            "Authorization": "Bearer " + grant.get_secret_value(),
                            "X-Gmail-Access-Token": token,
                        },
                    )
                    result = response.json()["result"]
                    if result["isError"]:
                        assert (
                            result["structuredContent"]["error"]["code"]
                            == "INVALID_GRANT"
                        )
                    return bool(result["isError"])

                assert (
                    await call("other")
                    and await call(token="wrong")
                    and await call(operation="search_emails")
                )
                assert not f.requests and not f.ledger.seen
                assert not await call() and await call()
                assert len(f.requests) == 1

    asyncio.run(run())


def test_owner_refresh_and_fencing() -> None:
    async def run() -> None:
        f = Fixture()
        async with f.app.app.router.lifespan_context(f.app.app):
            with pytest.raises(PermissionError):
                await f.gateway.get_message(
                    AuthorizationContext(f.owner.tenant_id, uuid4()), "m_1"
                )
            f.db.scalar.return_value = None
            with pytest.raises(PermissionError):
                await f.gateway.get_message(f.owner, "m_1")
            f.tokens.access.assert_not_called()
            f.db.scalar.return_value = 1
            f.reject = True
            new = Access(f.access.connection_id, 2, SecretStr("second"), 2)
            f.tokens.access.side_effect = [f.access, new]
            assert (await f.gateway.get_message(f.owner, "m_1")).subject == "Fixture"
            f.tokens.access.assert_awaited_with(f.owner, f.access)
            assert len(f.ledger.seen) == 2 and f.requests == [
                "Bearer first",
                "Bearer second",
            ]
            f.tokens.access.side_effect = None
            f.reject = False
            f.db.scalar.side_effect = [1, 1, 1, None]
            with pytest.raises(PermissionError, match="Inactive connection"):
                await f.gateway.get_message(f.owner, "m_1")

    asyncio.run(run())


def test_timeout_and_schema_mismatch() -> None:
    async def run() -> None:
        f = Fixture()
        async with f.app.app.router.lifespan_context(f.app.app):
            with patch("contextops.modules.integrations.mcp_client.TOOLS", {}):
                with pytest.raises(AuthError) as error:
                    await f.gateway.get_message(f.owner, "m_1")
                assert error.value.status == 502 and not f.requests
            f.slow = True
            with patch("contextops.modules.integrations.mcp_client.OVERALL", 0.5):
                with pytest.raises(AuthError) as error:
                    await f.gateway.get_message(f.owner, "m_1")
                assert error.value.status == 504

    asyncio.run(run())
