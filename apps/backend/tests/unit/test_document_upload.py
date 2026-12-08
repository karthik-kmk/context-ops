import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from contextops.modules.documents.domain import (
    NewDocument,
    NewDocumentVersion,
    Visibility,
)
from contextops.modules.documents.local_storage import LocalDocumentStorage
from contextops.modules.documents.upload import (
    UploadDocument,
    UploadMetadata,
    UploadReceipt,
    UploadRolledBack,
    UploadTransaction,
)
from contextops.modules.identity.auth import AuthContext
from contextops.modules.identity.domain import Role

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux storage adapter")


class StoreProbe:
    def __init__(
        self, failure: Exception | None = None, *, pause: bool = False
    ) -> None:
        self.failure = failure
        self.pause = pause
        self.entered = asyncio.Event()

    @asynccontextmanager
    async def transaction(
        self, actor: AuthContext, session_digest: bytes
    ) -> AsyncIterator[UploadTransaction]:
        yield self
        if self.failure is not None:
            raise self.failure

    async def persist(
        self,
        document: NewDocument,
        version: NewDocumentVersion,
        key_hash: bytes,
        fingerprint: bytes,
        correlation: UUID,
    ) -> UploadReceipt:
        self.entered.set()
        if self.pause:
            await asyncio.Future()
        return UploadReceipt(
            document.id,
            document.name,
            document.visibility,
            version.id,
            datetime.now(UTC),
        )


async def _upload(root: Path, store: StoreProbe) -> UploadReceipt:
    async def stream() -> AsyncIterator[bytes]:
        yield b"%PDF-1.7\nsynthetic"

    actor = AuthContext(uuid4(), uuid4(), Role.EMPLOYEE, uuid4(), False)
    metadata = UploadMetadata.from_input("sample.pdf", Visibility.PRIVATE, None, None)
    return await UploadDocument(LocalDocumentStorage(root), store).execute(
        actor, bytes(32), metadata, "test-key", stream(), uuid4()
    )


@pytest.mark.parametrize(
    ("failure", "remaining"),
    [
        (UploadRolledBack("definite rollback"), 0),
        (ConnectionError("lost commit response"), 1),
    ],
)
def test_upload_cleans_only_on_definite_rollback(
    tmp_path: Path,
    failure: Exception,
    remaining: int,
) -> None:
    async def exercise() -> None:
        with pytest.raises(type(failure)):
            await _upload(tmp_path, StoreProbe(failure))
        assert len(list(tmp_path.rglob("source.pdf"))) == remaining

    asyncio.run(exercise())


def test_cancellation_before_commit_cleans_source(tmp_path: Path) -> None:
    async def exercise() -> None:
        store = StoreProbe(pause=True)
        task = asyncio.create_task(_upload(tmp_path, store))
        await asyncio.wait_for(store.entered.wait(), timeout=5)
        assert len(list(tmp_path.rglob("source.pdf"))) == 1
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not list(tmp_path.rglob("source.pdf"))

    asyncio.run(exercise())
