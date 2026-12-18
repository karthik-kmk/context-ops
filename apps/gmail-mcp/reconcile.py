"""Private, read-only verification of an already dispatched Gmail operation."""

import asyncio
import base64
import json
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses
from typing import Any

import httpx
from gmail_read.contracts import Success
from gmail_read.provider import ID, ProviderError, Read, private_read
from gmail_read.writes import SCHEMAS, Check, Created, Draft, Match, Reply, Sent
from grants import CheckGrant, Verifier
from mcp.types import CallToolResult
from pydantic import SecretStr
from write_tools import failure


async def lookup(read: Read, grant: CheckGrant, check: Check) -> Sent | Created | None:
    email = SCHEMAS[check.action_type].model_validate(check.payload)
    draft = isinstance(email, Draft)
    collection = "drafts" if draft else "messages"
    profile = json.loads(await read.get("profile", []))
    if profile["emailAddress"].casefold() != grant.account.casefold():
        return None
    query = "rfc822msgid:" + grant.rfc_message_id[1:-1]
    page = json.loads(
        await read.get(
            collection,
            [("q", query), ("maxResults", "2"), ("includeSpamTrash", "true")],
        )
    )
    hits = page.get(collection, [])
    if len(hits) != 1 or page.get("nextPageToken"):
        return None
    item = hits[0]
    key = ID.validate_python(item["id"])
    record = json.loads(await read.get(collection + "/" + key, [("format", "raw")]))
    if record["id"] != key:
        return None
    candidate = record["message"] if draft else record
    ref = item["message"] if draft else item
    if (
        candidate["id"] != ref["id"]
        or ref.get("threadId", candidate["threadId"]) != candidate["threadId"]
    ):
        return None
    labels = set(candidate["labelIds"])
    if (
        ("DRAFT" if draft else "SENT") not in labels
        or ("SENT" if draft else "DRAFT") in labels
        or "TRASH" in labels
    ):
        return None
    raw = candidate["raw"]
    data = base64.b64decode(raw + "=" * (-len(raw) % 4), altchars=b"-_", validate=True)
    mime = BytesParser(policy=policy.default).parsebytes(data)
    if (
        mime.defects
        or mime.is_multipart()
        or mime.get_content_type() != "text/plain"
        or mime.get_filename()
    ):
        return None

    def header(name: str) -> str:
        values = mime.get_all(name, [])
        if len(values) > 1 or any(getattr(v, "defects", ()) for v in values):
            raise ValueError
        return str(values[0]) if values else ""

    if (
        header("Message-ID") != grant.rfc_message_id
        or header("Subject") != email.subject
    ):
        return None
    for name, expected in (
        ("From", [grant.account]),
        ("To", email.to),
        ("Cc", email.cc),
        ("Bcc", getattr(email, "bcc", [])),
    ):
        value = header(name)
        actual = [a for _, a in getaddresses([value])] if value else []
        if actual != expected:
            return None
    if isinstance(email, (Reply, Draft)) and email.thread_id:
        if email.thread_id != candidate["threadId"] or not email.reply_to_message_id:
            return None
        parent = json.loads(
            await read.get(
                "messages/" + email.reply_to_message_id,
                [("format", "metadata"), ("metadataHeaders", "Message-ID")],
            )
        )
        ids = [
            h["value"]
            for h in parent["payload"]["headers"]
            if h["name"].lower() == "message-id"
        ]
        if (
            parent["id"] != email.reply_to_message_id
            or parent["threadId"] != email.thread_id
            or ids != [header("In-Reply-To")]
            or not ids[0]
            or header("References").split()[-1:] != ids
        ):
            return None
    elif header("In-Reply-To") or header("References"):
        return None
    expected_body = email.body.replace("\r\n", "\n").replace("\r", "\n")
    if not expected_body.endswith("\n"):
        expected_body += "\n"
    if (
        mime.get_content(errors="strict").replace("\r\n", "\n") != expected_body
        or mime.defects
    ):
        return None
    if draft:
        return Created(
            draft_id=key, message_id=candidate["id"], thread_id=candidate["threadId"]
        )
    return Sent(message_id=key, thread_id=candidate["threadId"])


async def reconcile(
    verifier: Verifier,
    transport: httpx.AsyncBaseTransport | None,
    arguments: dict[str, Any],
    signed: str,
    token: str,
    deadline: float,
) -> CallToolResult:
    try:
        check = Check.model_validate(arguments)
        grant = await verifier.authorize_check(signed, token, check)
        async with httpx.AsyncClient(transport=transport, trust_env=False) as http:
            read = Read(http, SecretStr(token), deadline, asyncio.Semaphore(1))
            match = await private_read(lookup(read, grant, check), deadline)
        result = Success[Match](data=Match(match=match))
        return CallToolResult(
            content=[], structuredContent=result.model_dump(mode="json")
        )
    except PermissionError:
        return failure("INVALID_EXECUTION_GRANT")
    except (
        ValueError,
        TypeError,
        LookupError,
        AttributeError,
        ProviderError,
        RuntimeError,
        httpx.HTTPError,
        TimeoutError,
    ):
        return failure("GMAIL_OUTCOME_UNCERTAIN", unknown=True)
