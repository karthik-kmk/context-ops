import asyncio
import logging
from base64 import urlsafe_b64encode
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from contextops.modules.identity.auth import AuthError
from contextops.modules.integrations import gmail
from contextops.modules.integrations.mime import RawMessage, message
from contextops.modules.integrations.tokens import Access
from contextops.shared.database import AuthorizationContext

OWNER = AuthorizationContext(uuid4(), uuid4())


def part(data: bytes, kind: str = "text/plain") -> dict:
    return {
        "mimeType": kind,
        "body": {
            "data": urlsafe_b64encode(data).decode().rstrip("="),
            "size": len(data),
        },
    }


def raw(index: int = 1, payload: dict | None = None) -> dict:
    return dict(
        id=f"m_{index}",
        threadId="Th-01",
        internalDate=str(index * 1000),
        labelIds=["UNREAD", "Custom"],
        snippet="preview",
        payload=payload or part(b"private-body"),
    )


def parse(payload: dict):
    return message(RawMessage.model_validate(raw(payload=payload)))


def test_nested():
    plain = part(b"caf\xe9")
    plain["headers"] = [
        dict(name="Content-Type", value="text/plain; charset=iso-8859-1")
    ]
    attachment = dict(part(b"attachment-secret"), filename="data.txt")
    image = dict(
        mimeType="image/png",
        filename="pic.png",
        body=dict(attachmentId="private-id", size=300),
    )
    payload = dict(
        mimeType="multipart/mixed",
        headers=[
            dict(name="From", value="=?UTF-8?Q?Jos=C3=A9?= <sender@example.invalid>"),
            dict(name="To", value="a@example.invalid, b@example.invalid"),
            dict(name="Cc", value="cc@example.invalid"),
            dict(name="Bcc", value="bcc@example.invalid"),
            dict(name="Subject", value="=?UTF-8?B?SGVsbG8=?="),
        ],
        parts=[
            dict(
                mimeType="multipart/alternative",
                parts=[
                    dict(
                        mimeType="multipart/related",
                        parts=[part(b"<b>alternative</b>", "text/html"), image],
                    ),
                    plain,
                ],
            ),
            attachment,
            plain,
        ],
    )
    result = parse(payload)
    assert result.body_text == "café" and not result.body_truncated
    assert result.subject == "Hello" and result.sender.name == "José"
    assert (
        len(result.recipients.to) == 2
        and result.recipients.bcc[0].email == "bcc@example.invalid"
    )
    assert result.recipients.cc[0].email == "cc@example.invalid"
    assert result.received_at == datetime.fromtimestamp(1, UTC)
    assert result.is_unread and result.labels == ("UNREAD", "Custom")
    assert [a.filename for a in result.attachments] == ["pic.png", "data.txt"]
    assert result.has_attachments and result.attachments[0].size == 300


def test_html_and_limits():
    html = b'<style>hidden</style><img src="https://private"><script>alert(1)</script><p>Hello &amp; <a href="javascript:bad">world</a></p>'
    result = parse(part(html, "text/html"))
    assert result.body_text == "Hello & world" and result.body_html is None
    assert parse({"body": {"data": "%invalid!"}}).body_truncated
    result = parse(part(("€" * 60000).encode()))
    assert result.body_truncated and len(result.body_text.encode()) == 65535
    node = part(b"deep")
    for _ in range(15):
        node = dict(mimeType="multipart/mixed", parts=[node])
    assert parse(node).body_truncated and not parse(node).body_text
    bad = part(b"\xff")
    bad["headers"] = [dict(name="Content-Type", value="text/plain; charset=invalid")]
    assert parse(bad).body_truncated


class Tokens:
    def __init__(self):
        self.id = uuid4()
        self.count = self.verified = self.revoked_count = 0

    async def access(self, owner, rejected=None):
        assert owner == OWNER
        if rejected:
            self.count += 1
        return Access(
            self.id, 7, SecretStr(f"private-token-{self.count}"), 1 + self.count
        )

    async def verify(self, owner, access):
        assert owner == OWNER and access.connection_id == self.id
        self.verified += 1

    async def revoked(self, owner, access):
        self.revoked_count += 1


def test_pagination(caplog):
    caplog.set_level(logging.INFO)

    async def run():
        active = peak = 0
        tokens = Tokens()

        async def handler(request):
            nonlocal active, peak
            assert request.url.host == "gmail.googleapis.com"
            assert request.method == "GET"
            if request.url.path.endswith("/messages"):
                params = request.url.params
                assert params["q"] == "private-query +&?#"
                assert params.get_list("labelIds") == ["INBOX", "UNREAD"]
                assert (
                    params["maxResults"] == "50"
                    and params["pageToken"] == "private-page+/="
                )
                return httpx.Response(
                    200,
                    json=dict(
                        messages=[
                            dict(id=f"m_{i}", threadId="Th-01") for i in range(11)
                        ],
                        nextPageToken="opaque+=",
                    ),
                )
            assert "data" not in request.url.params["fields"]
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.01)
            active -= 1
            index = int(request.url.path.split("_")[-1])
            if request.headers["authorization"].endswith("-0"):
                return httpx.Response(401)
            return httpx.Response(
                200,
                json=raw(
                    index,
                    dict(
                        mimeType="multipart/mixed", parts=[dict(filename="report.pdf")]
                    ),
                ),
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            gateway = gmail.GmailGateway(client, tokens)
            page = await gateway.list_messages(
                OWNER,
                query="private-query +&?#",
                labels=("INBOX", "UNREAD"),
                limit=50,
                page_token="private-page+/=",
            )
            assert [s.id for s in page.items] == [f"m_{i}" for i in range(11)]
            assert page.next_cursor == "opaque+=" and all(
                s.has_attachments for s in page.items
            )
            assert peak == 5 and tokens.count == tokens.verified == 1
            with pytest.raises(ValueError):
                await gateway.list_messages(OWNER, limit=51)

    asyncio.run(run())
    assert "private-" not in caplog.text


def test_thread():
    async def run():
        async def handler(request):
            assert request.url.path.endswith("/threads/Th-01")
            return httpx.Response(
                200,
                json=dict(id="Th-01", messages=[raw(i) for i in reversed(range(55))]),
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            gateway = gmail.GmailGateway(client, Tokens())
            thread = await gateway.get_thread(OWNER, "Th-01")
            assert thread.message_count == 55 and thread.truncated
            assert [m.id for m in thread.messages] == [f"m_{i}" for i in range(5, 55)]
            earlier = await gateway.get_thread(
                OWNER, "Th-01", before=thread.next_cursor
            )
            assert (
                len(earlier.messages) == 5
                and not earlier.truncated
                and not earlier.next_cursor
            )

    asyncio.run(run())


@pytest.mark.parametrize(
    "statuses,delay,error",
    [
        ([401, 401], "0", "GMAIL_REAUTH_REQUIRED"),
        ([429, 200], "0", None),
        ([503, 200], "0", None),
        ([429], "60", "GMAIL_RATE_LIMITED"),
        ([302], "0", "GMAIL_INVALID_RESPONSE"),
        ([404], "0", "GMAIL_MESSAGE_NOT_FOUND"),
        ([503] * 3, "0", "GMAIL_UNAVAILABLE"),
    ],
)
def test_retry(statuses, delay, error):
    async def run():
        tokens = Tokens()

        async def handler(request):
            status = statuses.pop(0)
            return httpx.Response(
                status,
                json=raw() if status == 200 else {"error": "private-response"},
                headers={"Retry-After": delay, "Location": "https://example.invalid"},
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            gateway = gmail.GmailGateway(client, tokens)
            if error:
                with pytest.raises(AuthError) as caught:
                    await gateway.get_message(OWNER, "m_1")
                assert caught.value.code == error and "private" not in str(caught.value)
            else:
                assert (
                    await gateway.get_message(OWNER, "m_1")
                ).body_text == "private-body"
            if error == "GMAIL_REAUTH_REQUIRED":
                assert tokens.count == tokens.revoked_count == 1
        assert not statuses

    asyncio.run(run())


def test_deadline_and_cancellation(monkeypatch):
    async def run():
        started = asyncio.Event()

        async def handler(request):
            started.set()
            await asyncio.sleep(10)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            gateway = gmail.GmailGateway(client, Tokens())
            with pytest.raises(AuthError):
                await gateway.get_message(OWNER, "../invalid")
            assert not started.is_set()
            task = asyncio.create_task(gateway.get_message(OWNER, "m_1"))
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            monkeypatch.setattr(gmail, "OVERALL", 0.03)
            with pytest.raises(AuthError) as caught:
                await gateway.get_message(OWNER, "m_1")
            assert caught.value.code == "GMAIL_TIMEOUT"

    asyncio.run(run())
