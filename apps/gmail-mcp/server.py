import asyncio
import json
import logging
import os
import socket
from hmac import compare_digest
from pathlib import Path

import httpx
import uvicorn
from grants import PostgresLedger, Verifier
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from read_tools import register
from reconcile import reconcile
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import Message, Receive, Scope, Send


class Discovery:
    def __init__(
        self,
        secret: str,
        verifier: Verifier,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        if len(secret) < 32 or not secret.isascii() or secret.strip() != secret:
            raise ValueError("Configure MCP discovery authentication")
        self.verifier = verifier
        self.transport = transport
        self.authorization = f"Bearer {secret}".encode()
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
        register(server, verifier, transport)
        self.app = server.streamable_http_app()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope, receive)
        auth = request.headers.getlist("authorization")
        tokens = request.headers.getlist("x-gmail-access-token")
        discovery = len(auth) == 1 and compare_digest(
            auth[0].encode("latin1"), self.authorization
        )
        if (
            request.method != "POST"
            or request.url.path not in ("/mcp", "/internal/reconcile")
            or (request.url.path == "/internal/reconcile" and discovery)
            or len(auth) != 1
            or not auth[0].startswith("Bearer ")
            or (discovery and tokens)
            or (
                not discovery
                and (len(tokens) != 1 or not tokens[0] or not tokens[0].isascii())
            )
            or "origin" in request.headers
        ):
            await Response(status_code=401)(scope, receive, send)
            return
        try:
            body = bytearray()
            async with asyncio.timeout(5):
                async for chunk in request.stream():
                    body.extend(chunk)
                    if len(body) > 512 * 1024:
                        raise ValueError
            data = json.loads(body.decode())
            # Private worker endpoint, never registered as a discoverable MCP tool.
            if request.url.path == "/internal/reconcile":
                if not isinstance(data, dict):
                    raise ValueError
                result = await reconcile(
                    self.verifier,
                    self.transport,
                    data,
                    auth[0][7:],
                    tokens[0],
                    asyncio.get_running_loop().time() + 30,
                )
                await JSONResponse(
                    result.structuredContent, status_code=403 if result.isError else 200
                )(scope, receive, send)
                return
            if not isinstance(data, dict) or data.get("method") not in (
                (
                    "initialize",
                    "notifications/initialized",
                    "tools/list",
                    "ping",
                )
                if discovery
                else ("tools/call",)
            ):
                await Response(status_code=403)(scope, receive, send)
                return
        except (ValueError, RecursionError, TimeoutError):
            await Response(status_code=400)(scope, receive, send)
            return

        delivered = False

        async def replay() -> Message:
            nonlocal delivered
            if delivered:
                return await receive()
            delivered = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        async with asyncio.timeout(10 if discovery else 31):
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
    # Select the interface shared with PostgreSQL, never the egress bridge.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
        route.connect(("postgres", 5432))
        private_ip = route.getsockname()[0]
    uvicorn.run(
        create_app(),
        host=private_ip,
        port=8000,
        access_log=False,
        timeout_keep_alive=5,
        timeout_graceful_shutdown=10,
        proxy_headers=False,
    )
