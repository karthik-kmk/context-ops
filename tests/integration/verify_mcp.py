"""Run from the repo root with uv run --project apps/backend python tests/integration/verify_mcp.py."""

import asyncio
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

import psycopg
from contextops.modules.integrations.grants import GrantIssuer
from contextops.modules.integrations.tokens import Access
from contextops.shared.database import (
    AuthorizationContext,
    UnitOfWork,
    create_session_factory,
)
from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import create_async_engine

PROBE = '''
import asyncio, os
from pathlib import Path
import httpx
import psycopg
from grants import PostgresLedger, Verifier
url='http://gmail-mcp:8000/mcp'
assert os.getuid() != 0
with psycopg.connect(host='postgres',dbname='contextops',user='contextops_mcp',connect_timeout=5) as db:
    assert db.execute("""SELECT has_table_privilege(current_user,'integrations.mcp_execution_grants','INSERT'),
        has_table_privilege(current_user,'integrations.mcp_execution_grants','SELECT'),
        has_table_privilege(current_user,'integrations.credentials','SELECT'),
        has_table_privilege(current_user,'integrations.connections','SELECT'),
        row_security_active('integrations.mcp_execution_grants')""").fetchone()==(True,False,False,False,True)
with httpx.Client(timeout=5,transport=httpx.HTTPTransport(retries=5)) as client:
    assert client.post(url).status_code == 401
    assert client.post(url,headers={'Authorization':'Bearer '+signed}).status_code==401
    client.headers.update({'Authorization':'Bearer '+os.environ['MCP_DISCOVERY_TOKEN'],
        'Accept':'application/json, text/event-stream'})
    def call(method,params):
        return client.post(url,json=dict(jsonrpc='2.0',id=1,method=method,params=params))
    init=call('initialize',dict(protocolVersion='2025-06-18',capabilities={},
        clientInfo=dict(name='probe',version='1')))
    assert init.status_code==200 and 'serverInfo' in init.json()['result'],init.status_code
    assert client.post(url,json=dict(jsonrpc='2.0',method='notifications/initialized')).status_code==202
    tools=call('tools/list',{}).json()['result']['tools']
    assert sorted(t['name'] for t in tools)==['create_draft','get_email','get_email_thread','reply_to_thread','search_emails','send_email']
    assert call('tools/call',{}).status_code==403
async def race():
    v=Verifier(Path('/run/mcp-public.pem').read_bytes(),PostgresLedger())
    async def consume():
        await v.authorize(signed,'fixture','get_email',{'message_id':'example'})
    results=await asyncio.gather(consume(),consume(),return_exceptions=True)
    assert results.count(None)==1 and any(str(r)=='Execution grant already used' for r in results), results
asyncio.run(race())
'''


def verify(upgrade: bool, root: Path) -> None:
    env = dict(os.environ)
    for name in ("MIGRATOR", "APP", "WORKER", "DISPATCHER", "MAINTENANCE", "MCP"):
        env[f"CONTEXTOPS_{name}_PASSWORD"] = secrets.token_hex(24)
    env["POSTGRES_PASSWORD"] = secrets.token_hex(24)
    env["MCP_DISCOVERY_TOKEN"] = secrets.token_hex(24)
    key = generate_private_key(65537, 2048)
    public = root / "public.pem"
    public.write_bytes(
        key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    )
    override = root / "test.yaml"
    override.write_text(f"""
services:
  postgres:
    ports: !override ["127.0.0.1::5432"]
  gmail-mcp:
    volumes: !override ["{public.as_posix()}:/run/mcp-public.pem:ro"]
""")
    base = [
        "docker",
        "compose",
        "-p",
        "mcp-" + uuid4().hex[:12],
        "-f",
        "compose.yaml",
        "-f",
        str(override),
        "--profile",
        "gmail",
        "--profile",
        "db-tools",
    ]

    def compose(*args: str, data: str | None = None) -> str:
        return subprocess.run(
            [*base, *args],
            env=env,
            check=True,
            text=True,
            input=data,
            stdout=subprocess.PIPE,
            timeout=180,
        ).stdout.strip()

    try:
        compose("build", "gmail-mcp")
        compose("up", "-d", "--wait", "postgres")
        compose("run", "--rm", "db-provision")
        if upgrade:
            assert "020" in compose("run", "--rm", "flyway", "-target=20", "migrate")
        output = compose("run", "--rm", "flyway", "migrate")
        assert "021" in output, output
        compose("run", "--rm", "flyway", "validate")
        compose("up", "--no-deps", "-d", "gmail-mcp")
        port = int(compose("port", "postgres", "5432").split(":")[-1])
        owner = AuthorizationContext(uuid4(), uuid4())
        access = Access(uuid4(), 1, SecretStr("fixture"), 1)
        with psycopg.connect(
            host="127.0.0.1",
            port=port,
            dbname="contextops",
            user="contextops_admin",
            password=env["POSTGRES_PASSWORD"],
            autocommit=True,
        ) as db:
            db.execute(
                "INSERT INTO identity.tenants(id,name,slug) VALUES (%s,'Test','example')",
                (owner.tenant_id,),
            )
            db.execute(
                """INSERT INTO identity.users(id,tenant_id,email,full_name,password_hash)
                VALUES (%s,%s,'test@example.invalid','Fixture','synthetic-fixture')""",
                (owner.user_id, owner.tenant_id),
            )
            db.execute(
                """INSERT INTO integrations.connections(id,tenant_id,user_id,provider,provider_account_id,
                provider_email,status,granted_scopes,connected_at)
                VALUES (%s,%s,%s,'GMAIL','fixture','test@example.invalid','CONNECTED','{}',now())""",
                (access.connection_id, owner.tenant_id, owner.user_id),
            )
            assert db.execute("""SELECT count(*) FROM information_schema.table_privileges
                WHERE grantee='contextops_mcp' AND (table_name <> 'mcp_execution_grants'
                OR privilege_type <> 'INSERT')""").fetchone() == (0,)

            async def issue() -> str:
                engine = create_async_engine(
                    f"postgresql+psycopg://contextops_app:{env['CONTEXTOPS_APP_PASSWORD']}@127.0.0.1:{port}/contextops"
                )
                issuer = GrantIssuer(UnitOfWork(create_session_factory(engine)), key)
                try:
                    return (
                        await issuer.issue(
                            owner, access, "get_email", {"message_id": "example"}
                        )
                    ).get_secret_value()
                finally:
                    await engine.dispose()

            signed = asyncio.run(issue())
            compose(
                "run",
                "--no-deps",
                "--rm",
                "-T",
                "gmail-mcp",
                "/app/.venv/bin/python",
                "-",
                data="signed=" + repr(signed) + "\n" + PROBE,
            )
            assert db.execute(
                "SELECT count(*) FROM integrations.mcp_execution_grants"
            ).fetchone() == (1,)
        print("Upgrade passed" if upgrade else "Fresh passed", flush=True)
    finally:
        compose("down", "--volumes", "--rmi", "local")


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    with tempfile.TemporaryDirectory() as folder:
        for upgrade in (False, True):
            verify(upgrade, Path(folder))
