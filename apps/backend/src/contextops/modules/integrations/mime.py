"""Bounded decoding of Gmail's parsed MessagePart tree. Never emit HTML."""

import base64
import binascii
import re
from datetime import UTC, datetime, timedelta
from email.errors import HeaderParseError
from email.header import decode_header, make_header
from email.message import Message
from email.utils import getaddresses
from html.parser import HTMLParser
from typing import Annotated

from pydantic import BaseModel, Field

from .mail import Address, Attachment, EmailMessage, Recipients, Summary

BODY_LIMIT = 65536
DEPTH = 12
Identifier = Annotated[
    str, Field(min_length=1, max_length=512, pattern=r"^[A-Za-z0-9_~-]+$")
]


class Header(BaseModel):
    name: str = Field(max_length=256)
    value: str = Field(max_length=16384)


class Body(BaseModel):
    size: int = Field(default=0, ge=0)
    data: str = ""
    attachmentId: str = ""


class Part(BaseModel):
    mimeType: str = Field(default="text/plain", max_length=256)
    filename: str = Field(default="", max_length=1024)
    headers: list[Header] = Field(default_factory=list, max_length=256)
    body: Body = Field(default_factory=Body)
    parts: list["Part"] = Field(default_factory=list, max_length=256)

    def header(self, key: str) -> str:
        return ", ".join(h.value for h in self.headers if h.name.lower() == key)[:16384]


class RawMessage(BaseModel):
    id: Identifier
    threadId: Identifier
    internalDate: str = Field(pattern=r"^[0-9]{1,15}$")
    labelIds: tuple[str, ...] = Field(default=(), max_length=512)
    snippet: str = Field(default="", max_length=8192)
    payload: Part

    @property
    def received(self) -> datetime:
        return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(
            milliseconds=int(self.internalDate)
        )


class TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.text: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"head", "style", "script", "iframe", "object", "svg", "template"}:
            self.hidden += 1
        if tag in {"br", "p", "div", "li", "tr"} and not self.hidden:
            self.text.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if (
            tag in {"head", "style", "script", "iframe", "object", "svg", "template"}
            and self.hidden
        ):
            self.hidden -= 1

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.text.append(data)


def decoded(value: str) -> str:
    try:
        return str(make_header(decode_header(value)))
    except (LookupError, ValueError, HeaderParseError):
        return value


def addresses(value: str) -> tuple[Address, ...]:
    return tuple(
        Address(decoded(name), email) for name, email in getaddresses([value]) if email
    )


def decode_body(part: Part, charset: str) -> tuple[str, bool]:
    # Decode a bounded prefix ending at a complete base64 quantum.
    encoded = part.body.data[:131072]
    cut = len(encoded) < len(part.body.data)
    try:
        data = base64.b64decode(
            encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True
        )
    except (binascii.Error, ValueError):
        return "", True
    if not re.fullmatch(
        r"utf[-_]?(8|16|32)(le|be)?|(?:us-)?ascii|iso-?8859-\d{1,2}|latin-?1|(?:cp|windows-)125\d|shift_jis|gb18030|gbk|big5|euc-(jp|kr)",
        charset.lower(),
    ):
        charset = "utf-8"
        cut = True
    try:
        text = data.decode(charset)
    except (LookupError, UnicodeError, ValueError):
        text = data.decode("utf-8", "replace")
        cut = True
    if part.mimeType.lower() == "text/html":
        parser = TextExtractor()
        parser.feed(text)
        parser.close()
        text = "".join(parser.text).strip()
    return text, cut or len(data) < part.body.size


class Parser:
    def __init__(self, summary: bool) -> None:
        self.summary = summary
        self.attachments: list[Attachment] = []
        self.remaining = 512
        self.truncated = False

    def visit(self, part: Part, depth: int = 0) -> tuple[str, bool]:
        self.remaining -= 1
        if depth > DEPTH or self.remaining < 0:
            self.truncated = True
            return "", False
        kind = part.mimeType.lower()
        headers = Message()
        headers["Content-Type"] = part.header("content-type") or kind
        headers["Content-Disposition"] = part.header("content-disposition")
        filename = part.filename or headers.get_filename() or ""
        if (
            filename
            or part.body.attachmentId
            or headers.get_content_disposition() == "attachment"
            or not (
                kind.startswith("multipart/") or kind in ("text/plain", "text/html")
            )
        ):
            self.attachments.append(Attachment(decoded(filename), kind, part.body.size))
            if part.body.attachmentId and not filename and kind.startswith("text/"):
                self.truncated = True
            return "", False
        if kind.startswith("multipart/"):
            children = [self.visit(child, depth + 1) for child in part.parts]
            visible = [(s, plain) for s, plain in children if s.strip()]
            if not visible:
                return "", False
            if kind == "multipart/alternative":
                return max(visible, key=lambda item: item[1])
            if kind == "multipart/related":
                return visible[0]
            return "\n".join(dict.fromkeys(s for s, _ in visible)), all(
                p for _, p in visible
            )
        if self.summary:
            return "", False
        value, cut = decode_body(part, headers.get_content_charset() or "utf-8")
        self.truncated |= cut
        return value, kind == "text/plain"


def normalize(raw: RawMessage, *, summary: bool = False) -> Summary:
    parser = Parser(summary)
    value, _ = parser.visit(raw.payload)
    header = raw.payload.header
    senders = addresses(header("from"))
    fields = Summary(
        raw.id,
        raw.threadId,
        senders[0] if senders else None,
        decoded(header("subject")),
        raw.snippet,
        raw.received,
        raw.labelIds,
        "UNREAD" in raw.labelIds,
        bool(parser.attachments),
    )
    if summary:
        return fields
    data = value.encode("utf-8", errors="replace")
    return EmailMessage(
        fields.id,
        fields.thread_id,
        fields.sender,
        fields.subject,
        fields.snippet,
        fields.received_at,
        fields.labels,
        fields.is_unread,
        fields.has_attachments,
        Recipients(
            addresses(header("to")), addresses(header("cc")), addresses(header("bcc"))
        ),
        data[:BODY_LIMIT].decode("utf-8", "ignore"),
        parser.truncated or len(data) > BODY_LIMIT,
        tuple(parser.attachments),
    )


def message(raw: RawMessage) -> EmailMessage:
    result = normalize(raw)
    assert isinstance(result, EmailMessage)
    return result
