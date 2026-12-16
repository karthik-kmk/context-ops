import asyncio
import json
import logging
import os
from hmac import compare_digest
from pathlib import Path

import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

from grants import PostgresLedger, Verifier


class Discovery:
    def __init__(self, secret: str, verifier: Verifier):
        if len(secret) < 32 or not secret.isascii() or secret.strip() != secret:
            raise ValueError("Configure MCP discovery authentication")
        self.authorization = f"Bearer {secret}".encode()
        self.verifier = verifier
        server = FastMCP(
            "ContextOps Gmail",
            stateless_http=True,
            json_response=True,
            transport_security=TransportSecuritySettings(
                enable_dns_rebinding_protection=True,
                allowed_hosts=["gmail-mcp:8000"],
                allowed_origins=[],
            ),
        )
        self.app = server.streamable_http_app()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope, receive)
        auth = request.headers.getlist("authorization")
        if (
            request.method != "POST"
            or request.url.path != "/mcp"
            or len(auth) != 1
            or not compare_digest(auth[0].encode("latin1"), self.authorization)
            or "x-gmail-access-token" in request.headers
            or "origin" in request.headers
        ):
            await Response(status_code=401)(scope, receive, send)
            return
        try:
            body = bytearray()
            async with asyncio.timeout(5):
                async for chunk in request.stream():
                    body.extend(chunk)
                    if len(body) > 65536:
                        raise ValueError
            data = json.loads(body.decode())
            if not isinstance(data, dict) or data.get("method") not in (
                "initialize",
                "notifications/initialized",
                "tools/list",
                "ping",
            ):
                await Response(status_code=403)(scope, receive, send)
                return
        except (ValueError, RecursionError, TimeoutError):
            await Response(status_code=400)(scope, receive, send)
            return

        async def replay() -> dict[str, object]:
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        async with asyncio.timeout(10):
            await self.app(scope, replay, send)


def create_app() -> Discovery:
    # SDK diagnostics can include request content.
    logging.getLogger("mcp").setLevel(logging.CRITICAL)
    if not os.environ.get("PGPASSWORD"):
        raise ValueError("Configure replay ledger credentials")
    return Discovery(
        os.environ["MCP_DISCOVERY_TOKEN"],
        Verifier(Path("/run/mcp-public.pem").read_bytes(), PostgresLedger()),
    )


if __name__ == "__main__":
    uvicorn.run(
        create_app(),
        host="0.0.0.0",
        port=8000,
        access_log=False,
        timeout_keep_alive=5,
        timeout_graceful_shutdown=10,
        proxy_headers=False,
    )
