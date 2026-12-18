"""Stateless SDK handlers. Only the HTTP request carries authorization."""

import asyncio
from dataclasses import asdict
from typing import Any

import httpx
from gmail_read.contracts import TOOLS, Error, Failure, Get, Search, Thread
from gmail_read.mail import Summary
from gmail_read.provider import OVERALL, ProviderError, Read, private_read
from gmail_read.writes import WRITE_TOOLS
from grants import Verifier
from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, Tool
from pydantic import SecretStr
from write_tools import write


def wire(item: Summary) -> dict[str, Any]:
    fields = asdict(item)
    fields["message_id"] = fields.pop("id")
    fields.pop("body_html", None)
    return fields


async def execute(read: Read, args: Search | Get | Thread) -> dict[str, Any]:
    if isinstance(args, Search):
        page = await read.list_messages(
            query=args.query, limit=args.limit, page_token=args.page_token
        )
        return {
            "messages": tuple(wire(item) for item in page.items),
            "next_page_token": page.next_cursor,
        }
    if isinstance(args, Get):
        return wire(await read.get_message(args.message_id))
    thread = await read.get_thread(
        args.thread_id, limit=args.limit, before=args.page_token
    )
    return {
        "thread_id": thread.id,
        "subject": thread.subject,
        "message_count": thread.message_count,
        "messages": tuple(wire(item) for item in thread.messages),
        "truncated": thread.truncated,
        "next_page_token": thread.next_cursor,
    }


def failure(
    code: str, message: str, retryable: bool = False, *, started: bool = False
) -> CallToolResult:
    error = Error(
        error=Failure(
            code=code,
            message=message,
            retryable=retryable,
            outcome="UNKNOWN" if started else "NOT_EXECUTED",
        )
    )
    return CallToolResult(
        content=[], structuredContent=error.model_dump(mode="json"), isError=True
    )


def register(
    server: FastMCP, verifier: Verifier, transport: httpx.AsyncBaseTransport | None
) -> None:
    metadata = asyncio.Semaphore(5)
    # Use the SDK's protocol handlers to preserve both structuredContent and isError.
    sdk = server._mcp_server

    async def discover() -> list[Tool]:
        return [
            Tool(
                name=name,
                inputSchema=params.model_json_schema(),
                outputSchema=result.model_json_schema(),
            )
            for name, (params, result) in (TOOLS | WRITE_TOOLS).items()
        ]

    async def call(name: str, arguments: dict[str, Any]) -> CallToolResult:
        deadline = asyncio.get_running_loop().time() + OVERALL
        request = sdk.request_context.request
        if request is not None and name in WRITE_TOOLS:
            return await write(
                verifier,
                transport,
                name,
                arguments,
                request.headers["authorization"][7:],
                request.headers["x-gmail-access-token"],
                deadline,
            )
        if request is None or name not in TOOLS:
            return failure("INVALID_TOOL", "Unsupported tool.")
        params, result = TOOLS[name]
        try:
            args = params.model_validate(arguments)
        except ValueError:
            return failure("VALIDATION_ERROR", "Invalid mail request.")
        token = request.headers["x-gmail-access-token"]
        try:
            await verifier.authorize(
                request.headers["authorization"][7:], token, name, args.model_dump()
            )
        except PermissionError:
            return failure("INVALID_GRANT", "Execution denied.")
        try:
            async with httpx.AsyncClient(transport=transport, trust_env=False) as http:
                read = Read(http, SecretStr(token), deadline, metadata)
                data = await private_read(execute(read, args), deadline)
            warnings = []
            if data.get("truncated"):
                warnings.append("THREAD_TRUNCATED")
            if data.get("body_truncated") or any(
                m.get("body_truncated") for m in data.get("messages", ())
            ):
                warnings.append("BODY_TRUNCATED")
            response = result.model_validate(
                {"data": data, "warnings": warnings}, strict=False
            )
            return CallToolResult(
                content=[], structuredContent=response.model_dump(mode="json")
            )
        except ProviderError as exc:
            return failure(
                exc.code,
                exc.detail,
                exc.status in (429, 503, 504),
                started=exc.status in (502, 503, 504),
            )
        except (ValueError, TypeError, LookupError, httpx.HTTPError):
            return failure(
                "GMAIL_INVALID_RESPONSE", "Invalid Gmail response.", started=True
            )

    # The pinned SDK exposes an unannotated decorator for its list handler.
    sdk.list_tools()(discover)  # type: ignore[no-untyped-call]
    sdk.call_tool(validate_input=False)(call)
