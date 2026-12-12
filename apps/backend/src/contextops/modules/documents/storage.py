from collections.abc import AsyncIterable, AsyncIterator
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol
from uuid import UUID

PDF_MAX_BYTES = 25_000_000
PDF_MAX_PAGES = 200


class PdfErrorCode(StrEnum):
    TOO_LARGE = "DOCUMENT_TOO_LARGE"
    INVALID_SIGNATURE = "INVALID_PDF_SIGNATURE"
    MALFORMED = "PARSING_FAILED"
    ENCRYPTED = "PDF_ENCRYPTED"
    PAGE_LIMIT = "PDF_PAGE_LIMIT_EXCEEDED"
    NO_TEXT = "NO_EXTRACTABLE_TEXT"
    SOURCE_MISMATCH = "DOCUMENT_SOURCE_MISMATCH"


class PdfValidationError(ValueError):
    def __init__(self, code: PdfErrorCode) -> None:
        self.code = code
        super().__init__(code.value)


class StorageError(RuntimeError):
    pass


class StorageObjectMissing(StorageError):
    pass


class StorageObjectExists(StorageError):
    pass


@dataclass(frozen=True, slots=True)
class StoredSource:
    byte_count: int
    checksum: bytes


def source_key(tenant_id: UUID, document_id: UUID, version_id: UUID) -> str:
    return f"tenants/{tenant_id}/documents/{document_id}/{version_id}/source.pdf"


class DocumentStorage(Protocol):
    async def put(self, key: str, chunks: AsyncIterable[bytes]) -> StoredSource: ...

    def open(self, key: str) -> AbstractAsyncContextManager[AsyncIterator[bytes]]: ...

    async def delete(self, key: str) -> None: ...

    async def exists(self, key: str) -> bool: ...
