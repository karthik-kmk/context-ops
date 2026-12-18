"""Private Gmail mutations. Only a verified, consumed grant reaches the provider."""

import asyncio
import time
from base64 import urlsafe_b64encode
from email.message import EmailMessage
from email.policy import SMTP
from typing import Any

import httpx
from gmail_read.contracts import Error, Failure
from gmail_read.mime import RawMessage, message
from gmail_read.provider import REQUEST, ROOT
from gmail_read.writes import (
    WRITE_TOOLS,
    Draft,
    Email,
    MessageID,
    Reply,
    Send,
    verify_reference,
)
from grants import Verifier, WriteGrant
from mcp.types import CallToolResult
from pydantic import TypeAdapter

RFC_ID = TypeAdapter(MessageID)


def failure(code: str, *, unknown: bool = False) -> CallToolResult:
    error = Error(
        error=Failure(
            code=code,
            message="Gmail outcome uncertain." if unknown else "Gmail write denied.",
            outcome="UNKNOWN" if unknown else "NOT_EXECUTED",
            retryable=code == "GMAIL_ACCESS_TOKEN_EXPIRED",
        )
    )
    return CallToolResult(
        content=[], structuredContent=error.model_dump(mode="json"), isError=True
    )


async def envelope(
    http: httpx.AsyncClient, email: Email, grant: WriteGrant
) -> dict[str, str]:
    mime = EmailMessage(policy=SMTP)
    mime["Message-ID"] = grant.rfc_message_id
    mime["Subject"] = email.subject
    for header, values in (
        ("To", email.to),
        ("Cc", email.cc),
        ("Bcc", email.bcc if isinstance(email, Send) else []),
    ):
        if values:
            mime[header] = ", ".join(values)
    result: dict[str, str] = {}
    if (
        isinstance(email, (Reply, Draft))
        and email.reply_to_message_id
        and email.thread_id
    ):
        source = await http.get(
            ROOT + "messages/" + email.reply_to_message_id,
            params={
                "format": "metadata",
                "fields": "id,threadId,internalDate,payload(headers)",
            },
        )
        source.raise_for_status()
        raw = RawMessage.model_validate_json(source.content)
        verify_reference(email, message(raw))
        headers = raw.payload.headers

        def unique(name: str) -> str:
            values = [h.value for h in headers if h.name.lower() == name]
            if len(values) > 1:
                raise ValueError
            return values[0] if values else ""

        unique("subject")
        parent = RFC_ID.validate_python(unique("message-id"))
        chain = [RFC_ID.validate_python(v) for v in unique("references").split()]
        mime["In-Reply-To"] = parent
        mime["References"] = " ".join([*chain, parent])
        result["threadId"] = email.thread_id
    mime.set_content(email.body, subtype="plain", charset="utf-8", cte="base64")
    result["raw"] = urlsafe_b64encode(mime.as_bytes()).decode("ascii")
    return result


async def write(
    verifier: Verifier,
    transport: httpx.AsyncBaseTransport | None,
    name: str,
    arguments: dict[str, Any],
    signed: str,
    token: str,
    deadline: float,
) -> CallToolResult:
    params, result = WRITE_TOOLS[name]
    try:
        email = params.model_validate(arguments)
    except ValueError:
        return failure("INVALID_TOOL_ARGUMENTS")
    started = False
    try:
        async with asyncio.timeout_at(deadline):
            grant = await verifier.authorize_write(signed, token, name, email)
            async with httpx.AsyncClient(
                transport=transport,
                trust_env=False,
                follow_redirects=False,
                timeout=REQUEST,
                headers={"Authorization": "Bearer " + token},
            ) as http:
                payload = await envelope(http, email, grant)
                draft = name == "create_draft"
                if time.time() >= min(grant.exp, grant.approval_expires_at):
                    return failure("EXECUTION_GRANT_EXPIRED")
                started = True
                response = await http.post(
                    ROOT + ("drafts" if draft else "messages/send"),
                    json={"message": payload} if draft else payload,
                )
                if response.status_code == 401:
                    return failure("GMAIL_ACCESS_TOKEN_EXPIRED")
                if response.status_code == 403:
                    return failure("GMAIL_PERMISSION_DENIED")
                if not response.is_success:
                    return failure("GMAIL_OUTCOME_UNCERTAIN", unknown=True)
                body = response.json()
                sent = body["message"] if draft else body
                data = {"message_id": sent["id"], "thread_id": sent["threadId"]}
                if "threadId" in payload and data["thread_id"] != payload["threadId"]:
                    return failure("GMAIL_OUTCOME_UNCERTAIN", unknown=True)
                if draft:
                    data["draft_id"] = body["id"]
                confirmed = result.model_validate({"data": data})
                return CallToolResult(
                    content=[], structuredContent=confirmed.model_dump(mode="json")
                )
    except PermissionError as exc:
        if not started:
            return failure(
                {
                    "Execution grant already used": "EXECUTION_GRANT_REPLAYED",
                    "Payload hash mismatch": "PAYLOAD_HASH_MISMATCH",
                    "Expired execution grant": "EXECUTION_GRANT_EXPIRED",
                }.get(str(exc), "INVALID_EXECUTION_GRANT")
            )
    except httpx.HTTPStatusError as exc:
        if not started:
            return failure(
                {
                    401: "GMAIL_ACCESS_TOKEN_EXPIRED",
                    403: "GMAIL_PERMISSION_DENIED",
                    404: "GMAIL_NOT_FOUND",
                }.get(exc.response.status_code, "GMAIL_UNAVAILABLE")
            )
    except (
        ValueError,
        TypeError,
        LookupError,
        OverflowError,
        RecursionError,
        TimeoutError,
        httpx.HTTPError,
        asyncio.CancelledError,
    ):
        # Never pass raw SDK, MIME, credential or provider exceptions across the boundary.
        if not started:
            return failure("OPERATION_NOT_AUTHORIZED")
    return failure("GMAIL_OUTCOME_UNCERTAIN", unknown=True)
