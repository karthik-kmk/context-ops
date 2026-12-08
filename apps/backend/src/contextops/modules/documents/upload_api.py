import re
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from anyio import CancelScope, fail_after
from fastapi import APIRouter, Depends, Header, Request, Response
from pydantic import BaseModel
from starlette.datastructures import FormData, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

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
    require_auth,
    require_csrf_header,
)
from contextops.modules.identity.auth_security import ValkeyUserLimiter

from .domain import Visibility
from .storage import PDF_MAX_BYTES, PdfErrorCode, PdfValidationError, StorageError
from .upload import UploadDocument, UploadMetadata, authorize_visibility

_CHUNK_SIZE = 64 * 1024
_REQUEST_LIMIT = PDF_MAX_BYTES + _CHUNK_SIZE
_FIELDS = {"file", "name", "description", "visibility"}


class UploadResponse(BaseModel):
    id: UUID
    name: str
    visibility: Visibility
    status: Literal["PENDING"] = "PENDING"
    active_version_id: None = None
    latest_version_id: UUID
    created_at: datetime


@dataclass(frozen=True, slots=True)
class DocumentUploadHttp:
    service: UploadDocument
    limiter: ValkeyUserLimiter


def upload_http(request: Request) -> DocumentUploadHttp:
    http: DocumentUploadHttp | None = request.state.document_upload_http
    if http is None:
        raise AuthError(
            503, "UPLOAD_UNAVAILABLE", "Document upload is temporarily unavailable."
        )
    return http


def _invalid_form() -> AuthError:
    return AuthError(422, "VALIDATION_ERROR", "Invalid multipart document upload.")


def _too_large() -> AuthError:
    return AuthError(
        413, "DOCUMENT_TOO_LARGE", "The PDF exceeds the upload size limit."
    )


class _UploadParser(MultiPartParser):
    complete = False

    def on_end(self) -> None:
        self.complete = True


async def _bounded_body(request: Request) -> AsyncGenerator[bytes, None]:
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > _REQUEST_LIMIT:
            raise _too_large()
        for index in range(0, len(chunk), _CHUNK_SIZE):
            yield chunk[index : index + _CHUNK_SIZE]


@asynccontextmanager
async def _upload_form(request: Request) -> AsyncIterator[FormData]:
    content_type = request.headers.get("content-type", "")
    if content_type.partition(";")[0].strip().lower() != "multipart/form-data":
        raise AuthError(
            415, "UNSUPPORTED_FILE_TYPE", "A multipart PDF upload is required."
        )
    lengths = request.headers.getlist("content-length")
    if lengths:
        if len(lengths) != 1 or re.fullmatch(r"[0-9]{1,12}", lengths[0]) is None:
            raise _invalid_form()
        if int(lengths[0]) > _REQUEST_LIMIT:
            raise _too_large()
    parser = _UploadParser(
        request.headers,
        _bounded_body(request),
        max_files=1,
        max_fields=3,
        max_part_size=8192,
    )
    try:
        with fail_after(30):
            form = await parser.parse()
    except MultiPartException:
        raise _invalid_form() from None
    except TimeoutError:
        raise AuthError(
            408, "UPLOAD_TIMEOUT", "Reading the upload timed out."
        ) from None
    except OSError:
        raise AuthError(
            503, "UPLOAD_UNAVAILABLE", "Document upload is temporarily unavailable."
        ) from None
    try:
        if not parser.complete:
            raise _invalid_form()
        yield form
    finally:
        with CancelScope(shield=True):
            await form.close()


async def _file_chunks(file: UploadFile) -> AsyncIterator[bytes]:
    while chunk := await file.read(_CHUNK_SIZE):
        yield chunk


router = APIRouter(
    prefix="/api/v1/documents", tags=["documents"], route_class=AuthRoute
)


@router.post(
    "",
    status_code=202,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": ["file", "visibility"],
                        "properties": {
                            "file": {"type": "string", "format": "binary"},
                            "name": {"type": "string", "maxLength": 255},
                            "description": {"type": "string", "maxLength": 2000},
                            "visibility": {
                                "type": "string",
                                "enum": ["COMPANY", "PRIVATE"],
                            },
                        },
                    }
                }
            },
        }
    },
)
async def upload_document(
    request: Request,
    response: Response,
    actor: Annotated[AuthContext, Depends(require_auth)],
    _csrf: Annotated[None, Depends(require_csrf_header)],
    http: Annotated[DocumentUploadHttp, Depends(upload_http)],
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=1, max_length=128)
    ],
) -> UploadResponse:
    digest = session_digest(request.cookies.get(SESSION_COOKIE))
    if digest is None:
        raise unauthenticated()
    if len(request.headers.getlist("idempotency-key")) != 1:
        raise _invalid_form()
    await http.limiter.check(actor.tenant_id, actor.user_id)
    async with _upload_form(request) as form:
        for field in form:
            if field not in _FIELDS or len(form.getlist(field)) != 1:
                raise _invalid_form()
        file, visibility = form.get("file"), form.get("visibility")
        name, description = form.get("name"), form.get("description")
        if (
            not isinstance(file, UploadFile)
            or file.filename is None
            or not isinstance(visibility, str)
            or (name is not None and not isinstance(name, str))
            or (description is not None and not isinstance(description, str))
        ):
            raise _invalid_form()
        try:
            scope = Visibility(visibility)
        except ValueError:
            raise _invalid_form() from None
        authorize_visibility(actor.role, scope)
        if (file.content_type or "").lower() != "application/pdf":
            raise AuthError(
                415, "UNSUPPORTED_FILE_TYPE", "Only PDF files are supported."
            )
        if file.size is not None and file.size > PDF_MAX_BYTES:
            raise _too_large()
        metadata = UploadMetadata.from_input(file.filename, scope, name, description)
        try:
            receipt = await http.service.execute(
                actor,
                digest,
                metadata,
                idempotency_key,
                _file_chunks(file),
                correlation_id(),
            )
        except PdfValidationError as error:
            if error.code is PdfErrorCode.TOO_LARGE:
                raise _too_large() from None
            raise AuthError(
                422,
                "INVALID_PDF_SIGNATURE",
                "The source does not have a PDF signature.",
            ) from None
        except (StorageError, OSError):
            raise AuthError(
                503, "UPLOAD_UNAVAILABLE", "Document upload is temporarily unavailable."
            ) from None
    response.headers["Location"] = f"/api/v1/documents/{receipt.id}"
    return UploadResponse(
        id=receipt.id,
        name=receipt.name,
        visibility=receipt.visibility,
        latest_version_id=receipt.latest_version_id,
        created_at=receipt.created_at,
    )
