import base64
import hmac
import json
from collections.abc import Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from pydantic import BaseModel
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from contextops.modules.identity.auth import (
    AuthContext,
    AuthError,
    session_digest,
    unauthenticated,
)
from contextops.modules.identity.auth_api import (
    SESSION_COOKIE,
    AuthRoute,
    correlation_id,
    problem,
    require_auth,
    require_csrf_header,
)
from contextops.shared.database import AuthorizationContext, UnitOfWork

from .document_reads import PostgresDocumentReads
from .domain import DocumentStatus, VersionStatus, Visibility
from .lifecycle import (
    DocumentLifecycle,
    DownloadSource,
    Operation,
    file_unavailable,
    not_found,
)
from .postgres import PostgresDocumentRepository, PostgresDocumentVersionRepository
from .storage import DocumentStorage, StorageError


class ActiveVersion(BaseModel):
    id: UUID
    version_number: int
    page_count: int | None
    chunk_count: int
    file_size_bytes: int
    indexed_at: datetime | None


class LatestVersion(BaseModel):
    id: UUID
    version_number: int
    status: VersionStatus
    error_code: str | None


class DocumentResponse(BaseModel):
    id: UUID
    name: str
    description: str | None
    visibility: Visibility
    owner_user_id: UUID
    status: DocumentStatus
    active_version: ActiveVersion | None
    latest_version: LatestVersion | None
    created_at: datetime
    updated_at: datetime


class VersionResponse(LatestVersion):
    is_active: bool
    page_count: int | None
    chunk_count: int
    embedding_model: str | None
    created_at: datetime
    indexed_at: datetime | None


class Page[T](BaseModel):
    items: list[T]
    next_cursor: str | None
    has_more: bool


@dataclass(frozen=True, slots=True)
class DocumentHttp:
    uow: UnitOfWork
    cursor_key: bytes
    lifecycle: DocumentLifecycle

    def cursor(self, scope: Sequence[object], position: list[object]) -> str:
        payload = json.dumps(position, separators=(",", ":")).encode()
        return (
            base64.urlsafe_b64encode(self._sign(scope, payload) + payload)
            .decode()
            .rstrip("=")
        )

    def position(self, scope: Sequence[object], cursor: str) -> Any:
        try:
            if not 1 <= len(cursor) <= 256:
                raise ValueError
            raw = base64.b64decode(
                cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True
            )
            signature, payload = raw[:32], raw[32:]
            if not hmac.compare_digest(signature, self._sign(scope, payload)):
                raise ValueError
            return json.loads(payload)
        except (TypeError, ValueError) as error:
            raise AuthError(
                400, "INVALID_CURSOR", "The document cursor is invalid."
            ) from error

    def _sign(self, scope: Sequence[object], payload: bytes) -> bytes:
        return hmac.digest(
            self.cursor_key, json.dumps(scope).encode() + b":" + payload, "sha256"
        )


def document_http(request: Request) -> DocumentHttp:
    http: DocumentHttp | None = request.state.document_http
    if http is None:
        raise AuthError(
            503, "DOCUMENTS_UNAVAILABLE", "Documents are temporarily unavailable."
        )
    return http


Actor = Annotated[AuthContext, Depends(require_auth)]
Http = Annotated[DocumentHttp, Depends(document_http)]
Limit = Annotated[int, Query(ge=1, le=100)]
router = APIRouter(
    prefix="/api/v1/documents", tags=["documents"], route_class=AuthRoute
)


@router.get("")
async def list_documents(
    actor: Actor,
    http: Http,
    q: Annotated[str, Query(max_length=255, pattern=r"^[^\x00]*$")] = "",
    visibility: Visibility | None = None,
    status: DocumentStatus | None = None,
    limit: Limit = 20,
    cursor: str | None = None,
) -> Page[DocumentResponse]:
    q = q.strip().lower()
    scope: list[object] = [
        "documents-v1",
        str(actor.tenant_id),
        str(actor.user_id),
        q,
        visibility,
        status,
    ]
    before = None
    if cursor is not None:
        created, identifier = http.position(scope, cursor)
        before = (datetime.fromisoformat(created), UUID(identifier))
    try:
        async with http.uow.authenticated(
            AuthorizationContext(actor.tenant_id, actor.user_id)
        ) as session:
            rows = await PostgresDocumentReads(session).list(
                actor.tenant_id,
                actor.user_id,
                q,
                visibility,
                status,
                limit + 1,
                before,
            )
    except PermissionError:
        raise unauthenticated() from None
    items = [DocumentResponse.model_validate(row) for row in rows[:limit]]
    next_cursor = (
        http.cursor(scope, [items[-1].created_at.isoformat(), str(items[-1].id)])
        if len(rows) > limit
        else None
    )
    return Page(items=items, next_cursor=next_cursor, has_more=next_cursor is not None)


class PdfDownload(Response):
    media_type = "application/pdf"

    def __init__(self, storage: DocumentStorage, source: DownloadSource) -> None:
        super().__init__()
        self._storage = storage
        self._source = source

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async with AsyncExitStack() as stack:
            try:
                chunks = await stack.enter_async_context(
                    self._storage.open(self._source.key)
                )
            except StorageError:
                await problem(file_unavailable())(scope, receive, send)
                return
            filename = self._source.filename.replace("\\", "/").rsplit("/", 1)[-1]
            filename = "".join(char for char in filename if char.isprintable()).strip()
            encoded = quote(filename or "document.pdf", safe="")
            response = StreamingResponse(
                chunks,
                media_type=self.media_type,
                headers={
                    "Content-Disposition": f"attachment; filename=\"document.pdf\"; filename*=UTF-8''{encoded}",
                    "Cache-Control": "private, no-store",
                    "X-Content-Type-Options": "nosniff",
                },
            )
            await response(scope, receive, send)


@router.get(
    "/{document_id}/download",
    response_class=StreamingResponse,
    responses={
        200: {
            "content": {
                "application/pdf": {"schema": {"type": "string", "format": "binary"}}
            }
        }
    },
)
async def download_document(
    document_id: UUID,
    actor: Actor,
    http: Http,
    version_id: UUID | None = None,
) -> Response:
    source = await http.lifecycle.download(actor, document_id, version_id)
    if http.lifecycle.storage is None:
        raise file_unavailable()
    return PdfDownload(http.lifecycle.storage, source)


def _digest(request: Request) -> bytes:
    digest = session_digest(request.cookies.get(SESSION_COOKIE))
    if digest is None:
        raise unauthenticated()
    return digest


Csrf = Annotated[None, Depends(require_csrf_header)]
Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


class LifecycleResponse(BaseModel):
    document_id: UUID
    version_id: UUID
    version_number: int
    status: Literal["PENDING"] = "PENDING"


@router.delete("/{document_id}", status_code=204)
async def delete_document(
    document_id: UUID, request: Request, actor: Actor, _csrf: Csrf, http: Http
) -> Response:
    await http.lifecycle.delete(actor, _digest(request), document_id, correlation_id())
    return Response(status_code=204)


async def _start(
    request: Request,
    actor: AuthContext,
    http: DocumentHttp,
    document_id: UUID,
    operation: Operation,
    key: str,
) -> LifecycleResponse:
    if len(request.headers.getlist("idempotency-key")) != 1:
        raise AuthError(422, "VALIDATION_ERROR", "Invalid Idempotency-Key.")
    receipt = await http.lifecycle.start(
        actor, _digest(request), document_id, operation, key, correlation_id()
    )
    return LifecycleResponse.model_validate(receipt, from_attributes=True)


@router.post("/{document_id}/retry", status_code=202)
async def retry_document(
    document_id: UUID,
    request: Request,
    actor: Actor,
    _csrf: Csrf,
    http: Http,
    idempotency_key: Key,
) -> LifecycleResponse:
    return await _start(request, actor, http, document_id, "retry", idempotency_key)


@router.post("/{document_id}/reindex", status_code=202)
async def reindex_document(
    document_id: UUID,
    request: Request,
    actor: Actor,
    _csrf: Csrf,
    http: Http,
    idempotency_key: Key,
) -> LifecycleResponse:
    return await _start(request, actor, http, document_id, "reindex", idempotency_key)


@router.get("/{document_id}")
async def get_document(document_id: UUID, actor: Actor, http: Http) -> DocumentResponse:
    try:
        async with http.uow.authenticated(
            AuthorizationContext(actor.tenant_id, actor.user_id)
        ) as session:
            row = await PostgresDocumentReads(session).get(
                actor.tenant_id, actor.user_id, document_id
            )
    except PermissionError:
        raise unauthenticated() from None
    if row is None:
        raise not_found()
    return DocumentResponse.model_validate(row)


@router.get("/{document_id}/versions")
async def list_versions(
    document_id: UUID,
    actor: Actor,
    http: Http,
    limit: Limit = 20,
    cursor: str | None = None,
) -> Page[VersionResponse]:
    scope = [
        "document-versions-v1",
        str(actor.tenant_id),
        str(actor.user_id),
        str(document_id),
    ]
    before = http.position(scope, cursor)[0] if cursor is not None else None
    try:
        async with http.uow.authenticated(
            AuthorizationContext(actor.tenant_id, actor.user_id)
        ) as session:
            if await PostgresDocumentRepository(session).get(document_id) is None:
                raise not_found()
            versions = await PostgresDocumentVersionRepository(session).list(
                document_id,
                limit=limit + 1,
                before=before,
            )
    except PermissionError:
        raise unauthenticated() from None
    items = [
        VersionResponse.model_validate(version, from_attributes=True)
        for version in versions[:limit]
    ]
    next_cursor = (
        http.cursor(scope, [items[-1].version_number])
        if len(versions) > limit
        else None
    )
    return Page(items=items, next_cursor=next_cursor, has_more=next_cursor is not None)
