"""Disposable application, worker and MCP roles. Gmail is always a mock transport."""

import asyncio
import base64
import json
import os
from dataclasses import replace
from email import policy
from email.parser import BytesParser
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import jwt
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from pydantic import SecretStr
from test_action_api import exact, propose
from test_action_api import owner as owner
from test_document_upload_api import inspector as inspector
from test_execution import database
from test_mail_api import settings as settings

from contextops.modules.actions.gmail_write import Attempt, GmailWriter
from contextops.modules.integrations.grants import GrantIssuer
from contextops.modules.integrations.tokens import Access
from contextops.shared.config import WorkerSettings
from contextops.shared.database import AuthorizationContext

pytestmark = pytest.mark.skipif(
    not os.getenv("CONTEXTOPS_MCP_PASSWORD")
    or os.getenv("CONTEXTOPS_DATABASE_INTEGRATION") != "1",
    reason="requires -WriteGrantVerification",
)


@pytest.mark.parametrize(
    "operation,mode",
    [
        ("SEND_EMAIL", "ok"),
        ("CREATE_EMAIL_DRAFT", "ok"),
        ("REPLY_TO_THREAD", "ok"),
        ("SEND_EMAIL", "lost"),
        ("SEND_EMAIL", "malformed"),
    ],
)
def test_write(owner, inspector, monkeypatch, operation, mode):
    from grants import PostgresLedger, Verifier
    from server import Discovery

    c, h, _ = owner
    payload = dict(to=["test@EXAMPLE.invalid"], subject="Hello", body="private body")
    if operation == "REPLY_TO_THREAD":
        payload.update(thread_id="t1", reply_to_message_id="m1")
    path, proposal = propose(c, h, dict(action_type=operation, payload=payload))
    assert c.post(path + "/approve", headers=h, json=exact(proposal)).status_code == 202
    action = UUID(proposal["id"])
    claim = uuid4()
    inspector.execute(
        "UPDATE infra.jobs SET status='RUNNING',claim_token=%s,lease_expires_at=now()+interval '2 minutes' WHERE resource_id=%s",
        (claim, action),
    )
    conn, version = inspector.execute(
        "UPDATE actions.actions SET status='EXECUTING' WHERE id=%s RETURNING connection_id,connection_version",
        (action,),
    ).fetchone()
    tenant, user, aid, vid = inspector.execute(
        """INSERT INTO actions.action_attempts
        (tenant_id,user_id,action_id,action_version_id,approval_id,attempt_number,status,operation_key,rfc_message_id,started_at,dispatch_started_at)
        SELECT tenant_id,user_id,action_id,action_version_id,id,1,'DISPATCHING',gen_random_uuid(),'<stable@example.invalid>',now(),now()
        FROM actions.action_approvals WHERE action_id=%s RETURNING tenant_id,user_id,id,action_version_id""",
        (action,),
    ).fetchone()
    attempt = Attempt(AuthorizationContext(tenant, user), action, vid, aid, claim, None)
    monkeypatch.setenv("PGPASSWORD", os.environ["CONTEXTOPS_MCP_PASSWORD"])
    key = generate_private_key(65537, 2048)
    verifier = Verifier(
        key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo),
        PostgresLedger(),
    )
    access = Access(conn, version, SecretStr("fake-access"), 1)
    tokens = AsyncMock()
    tokens.access.return_value = access
    posts = []
    calls = []

    async def provider(req):
        assert req.headers["authorization"] == "Bearer fake-access"
        assert inspector.execute(
            """SELECT count(*) FROM integrations.mcp_execution_grants g JOIN actions.action_attempts x
            ON g.jti=x.mcp_grant_jti AND g.action_id=x.action_id JOIN actions.action_versions v ON x.action_version_id=v.id
            WHERE x.id=%s AND g.payload_hash=v.payload_hash""",
            (aid,),
        ).fetchone() == (1,)
        if req.method == "GET":
            assert req.url.path.endswith("/messages/m1")
            return httpx.Response(
                200,
                json=dict(
                    id="m1",
                    threadId="t1",
                    internalDate="1000",
                    payload=dict(
                        headers=[
                            dict(name="From", value="test@example.invalid"),
                            dict(name="Subject", value="Hello"),
                            dict(name="Message-ID", value="<parent@example.invalid>"),
                            dict(name="References", value="<root@example.invalid>"),
                        ]
                    ),
                ),
            )
        posts.append(req)
        if mode == "lost":
            raise httpx.ReadTimeout("uncertain")
        if mode == "malformed":
            return httpx.Response(200, json={})
        data = dict(id="msg", threadId="t1")
        return httpx.Response(
            200,
            json=dict(id="draft", message=data)
            if operation == "CREATE_EMAIL_DRAFT"
            else data,
        )

    app = Discovery("d" * 40, verifier, httpx.MockTransport(provider))
    asgi = httpx.ASGITransport(app=app)

    async def forward(req):
        body = json.loads(req.content)
        if body["method"] == "tools/call":
            calls.append((req.headers["authorization"][7:], body))
            if mode == "ok" and operation == "SEND_EMAIL":
                duplicate = httpx.Request(
                    "POST", req.url, headers=req.headers, content=req.content
                )
                responses = await asyncio.gather(
                    asgi.handle_async_request(req), asgi.handle_async_request(duplicate)
                )
                for response in responses:
                    await response.aread()
                return next(
                    response
                    for response in responses
                    if not response.json()["result"]["isError"]
                )
        return await asgi.handle_async_request(req)

    async def exercise():
        async with (
            database(WorkerSettings(document_storage_root="/tmp/fixture")) as uow,
            app.app.router.lifespan_context(app.app),
        ):
            writer = GmailWriter(
                GrantIssuer(uow, key),
                tokens,
                httpx.MockTransport(forward),
                SecretStr("d" * 40),
            )
            for invalid in (
                replace(attempt, version_id=uuid4()),
                replace(attempt, claim_token=uuid4()),
                replace(attempt, execution_id=uuid4()),
            ):
                assert (await writer.dispatch(invalid)).status == "NOT_EXECUTED"
            assert not calls
            result = await writer.dispatch(attempt)
            assert len(calls) == 1 and len(posts) == 1, result
            if mode == "ok":
                assert (
                    result.status == "CONFIRMED" and result.provider.message_id == "msg"
                )
                if operation == "CREATE_EMAIL_DRAFT":
                    assert result.provider.draft_id == "draft"
            else:
                assert result.status == "UNKNOWN"
            assert (await writer.dispatch(attempt)).status == "NOT_EXECUTED"
            signed, body = calls[0]
            claims = jwt.decode(
                signed,
                key.public_key(),
                algorithms=["RS256"],
                audience="contextops-gmail-mcp",
            )
            assert claims["action_version_id"] == str(vid)
            headers = {
                "Authorization": "Bearer " + signed,
                "X-Gmail-Access-Token": "fake-access",
                "Accept": "application/json, text/event-stream",
            }
            async with httpx.AsyncClient(
                transport=asgi, base_url="http://gmail-mcp:8000"
            ) as client:

                async def denied(token, request):
                    response = await client.post(
                        "/mcp",
                        headers={**headers, "Authorization": "Bearer " + token},
                        json=request,
                    )
                    assert response.json()["result"]["isError"]

                await denied(signed, body)
                for field, value in (
                    ("operation", "get_email"),
                    ("payload_hash", "0" * 64),
                    ("connection_version", version + 1),
                ):
                    altered = jwt.encode(
                        {**claims, field: value, "jti": str(uuid4())},
                        key,
                        algorithm="RS256",
                    )
                    await denied(altered, body)
            assert len(posts) == 1

    asyncio.run(exercise())
    if operation == "CREATE_EMAIL_DRAFT":
        with psycopg.connect(
            host="postgres", dbname="contextops", user="contextops_mcp", autocommit=True
        ) as ledger:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                ledger.execute("SELECT * FROM integrations.mcp_execution_grants")
            with (
                pytest.raises(psycopg.errors.InsufficientPrivilege),
                ledger.transaction(),
            ):
                ledger.execute(
                    "SELECT set_config('mcp.tenant_id',%s,true),set_config('mcp.user_id',%s,true)",
                    (str(tenant), str(uuid4())),
                )
                ledger.execute(
                    """INSERT INTO integrations.mcp_execution_grants
                    (jti,tenant_id,user_id,connection_id,connection_version,action_id,operation,payload_hash,issued_at,expires_at,consumed_at)
                    VALUES(gen_random_uuid(),%s,%s,%s,%s,%s,'create_draft',%s,now(),now()+interval '60 seconds',statement_timestamp())""",
                    (tenant, user, conn, version, action, bytes(32)),
                )
    req = posts[0]
    assert req.url.path.endswith(
        "/drafts" if operation == "CREATE_EMAIL_DRAFT" else "/messages/send"
    )
    content = json.loads(req.content)
    envelope = content.get("message", content)
    mime = BytesParser(policy=policy.default).parsebytes(
        base64.urlsafe_b64decode(envelope["raw"])
    )
    assert mime["Message-ID"] == "<stable@example.invalid>"
    assert mime["To"] == "test@example.invalid" and mime["Subject"] == "Hello"
    assert (
        mime.get_content_type() == "text/plain"
        and mime.get_content().strip() == "private body"
    )
    if operation == "REPLY_TO_THREAD":
        assert (
            envelope["threadId"] == "t1"
            and mime["In-Reply-To"] == "<parent@example.invalid>"
        )
        assert mime["References"] == "<root@example.invalid> <parent@example.invalid>"
    assert inspector.execute(
        "SELECT count(*) FROM integrations.mcp_execution_grants WHERE action_id=%s",
        (action,),
    ).fetchone() == (1,)
