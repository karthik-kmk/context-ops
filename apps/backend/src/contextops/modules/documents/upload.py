import json
import re
from collections.abc import AsyncIterable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from pathlib import PurePosixPath
from typing import Protocol
from unicodedata import normalize
from uuid import UUID, uuid4

from anyio import CancelScope
from structlog import get_logger

from contextops.modules.identity.auth import AuthContext, AuthError
from contextops.modules.identity.domain import Role

from .domain import NewDocument, NewDocumentVersion, Visibility
from .storage import DocumentStorage, source_key

_KEY = re.compile(r"[!-~]{1,128}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_LOG = get_logger()


def authorize_visibility(role: Role, visibility: Visibility) -> None:
    if visibility is Visibility.COMPANY and role is not Role.ADMIN:
        raise AuthError(403, "ADMIN_REQUIRED", "Administrator access is required.")


@dataclass(frozen=True, slots=True)
class UploadMetadata:
    name: str
    description: str | None
    visibility: Visibility
    filename: str

    @classmethod
    def from_input(
        cls,
        filename: str,
        visibility: Visibility,
        name: str | None,
        description: str | None,
    ) -> "UploadMetadata":
        filename = normalize(
            "NFC", filename.replace("\\", "/").rsplit("/", 1)[-1]
        ).strip()
        name = (
            normalize("NFC", name).strip()
            if name is not None
            else PurePosixPath(filename).stem
        )
        description = (
            normalize("NFC", description).strip() if description is not None else None
        )
        description = description or None
        if (
            not 1 <= len(filename) <= 255
            or filename in {".", ".."}
            or _CONTROL.search(filename)
            or not 1 <= len(name) <= 255
            or _CONTROL.search(name)
            or (
                description is not None
                and (len(description) > 2000 or "\x00" in description)
            )
        ):
            raise AuthError(422, "VALIDATION_ERROR", "Invalid document metadata.")
        return cls(name, description, visibility, filename)

    def fingerprint(self, checksum: bytes) -> bytes:
        payload = json.dumps(
            [
                1,
                checksum.hex(),
                self.filename,
                self.name,
                self.description,
                self.visibility,
            ],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return sha256(payload.encode()).digest()


@dataclass(frozen=True, slots=True)
class UploadReceipt:
    id: UUID
    name: str
    visibility: Visibility
    latest_version_id: UUID
    created_at: datetime


class UploadRolledBack(RuntimeError):
    """The database confirmed that the upload transaction did not commit."""


class UploadTransaction(Protocol):
    async def persist(
        self,
        document: NewDocument,
        version: NewDocumentVersion,
        key_hash: bytes,
        fingerprint: bytes,
        correlation: UUID,
    ) -> UploadReceipt: ...


class UploadStore(Protocol):
    def transaction(
        self, actor: AuthContext, session_digest: bytes
    ) -> AbstractAsyncContextManager[UploadTransaction]: ...


class UploadDocument:
    def __init__(self, storage: DocumentStorage, store: UploadStore) -> None:
        self._storage = storage
        self._store = store

    async def execute(
        self,
        actor: AuthContext,
        session_digest: bytes,
        metadata: UploadMetadata,
        idempotency_key: str,
        chunks: AsyncIterable[bytes],
        correlation: UUID,
    ) -> UploadReceipt:
        actor.require_password_changed()
        authorize_visibility(actor.role, metadata.visibility)
        if not _KEY.fullmatch(idempotency_key):
            raise AuthError(422, "VALIDATION_ERROR", "Invalid Idempotency-Key.")
        key_hash = sha256(idempotency_key.encode("ascii")).digest()
        document = NewDocument(
            uuid4(), metadata.name, metadata.visibility, metadata.description
        )
        version_id = uuid4()
        key = source_key(actor.tenant_id, document.id, version_id)
        source = await self._storage.put(key, chunks)
        preserve_source = False
        try:
            version = NewDocumentVersion(
                version_id,
                document.id,
                1,
                metadata.filename,
                source.byte_count,
                source.checksum,
            )
            async with self._store.transaction(actor, session_digest) as transaction:
                receipt = await transaction.persist(
                    document,
                    version,
                    key_hash,
                    metadata.fingerprint(source.checksum),
                    correlation,
                )
                preserve_source = receipt.id == document.id
            return receipt
        except UploadRolledBack:
            preserve_source = False
            raise
        except BaseException:
            if preserve_source:
                _LOG.warning(
                    "document_upload_commit_unconfirmed",
                    correlation_id=str(correlation),
                )
            raise
        finally:
            if not preserve_source:
                with CancelScope(shield=True):
                    try:
                        await self._storage.delete(key)
                    except Exception:
                        _LOG.warning(
                            "document_upload_source_cleanup_failed",
                            correlation_id=str(correlation),
                        )
