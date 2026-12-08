import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import ExitStack
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from threading import Event
from typing import BinaryIO
from uuid import uuid4

import pytest
from anyio import create_task_group, sleep_forever
from pypdf import PdfWriter
from pypdf.generic import (
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
)

from contextops.modules.documents.local_storage import LocalDocumentStorage
from contextops.modules.documents.pdf_validation import PdfValidator
from contextops.modules.documents.storage import (
    PDF_MAX_BYTES,
    PdfErrorCode,
    PdfValidationError,
    StorageError,
    StorageObjectExists,
    StorageObjectMissing,
    source_key,
)
from contextops.shared.config import Settings

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(
        sys.platform != "linux", reason="requires Linux storage primitives"
    ),
]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def new_key() -> str:
    return source_key(uuid4(), uuid4(), uuid4())


async def chunks(*blocks: bytes) -> AsyncIterator[bytes]:
    for block in blocks:
        yield block


def pdf(*, pages: int = 1, image_only: bool = False, encrypted: bool = False) -> bytes:
    writer = PdfWriter()
    for index in range(pages):
        page = writer.add_blank_page(width=72, height=72)
        content = DecodedStreamObject()
        if index == 0 and not image_only:
            font = DictionaryObject(
                {
                    NameObject("/Type"): NameObject("/Font"),
                    NameObject("/Subtype"): NameObject("/Type1"),
                    NameObject("/BaseFont"): NameObject("/Helvetica"),
                }
            )
            page[NameObject("/Resources")] = DictionaryObject(
                {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
            )
            content.set_data(b"BT /F1 12 Tf (Synthetic text) Tj ET")
        else:
            content.set_data(b"BI /W 1 /H 1 /BPC 8 /CS /G ID \xff\nEI")
        page.replace_contents(content)
    if encrypted:
        writer.encrypt("synthetic password")
    result = BytesIO()
    writer.write(result)
    return result.getvalue()


async def test_store_validate_read_and_delete(tmp_path: Path) -> None:
    storage = LocalDocumentStorage(tmp_path)
    key = new_key()
    data = pdf()
    assert not await storage.exists(key)
    with pytest.raises(StorageObjectMissing):
        async with storage.open(key):
            pytest.fail("missing source was opened")
    await storage.delete(key)
    stored = await storage.put(key, chunks(b"", data[:2], data[2:]))
    assert stored.byte_count == len(data)
    assert stored.checksum == sha256(data).digest()
    assert await storage.exists(key)
    async with storage.open(key) as source:
        await PdfValidator().validate(source)
    async with storage.open(key) as source:
        assert b"".join([chunk async for chunk in source]) == data
    await storage.delete(key)
    await storage.delete(key)
    assert not await storage.exists(key)
    assert not list(tmp_path.rglob("*.part"))


async def test_size_limit_and_cleanup(tmp_path: Path) -> None:
    async def sized(byte_count: int) -> AsyncIterator[bytes]:
        first = pdf()
        yield first
        remaining = byte_count - len(first)
        block = b" " * 65536
        while remaining > 0:
            chunk = block[:remaining]
            yield chunk
            remaining -= len(chunk)

    storage = LocalDocumentStorage(tmp_path)
    key = new_key()
    assert (await storage.put(key, sized(PDF_MAX_BYTES))).byte_count == 25_000_000
    assert (tmp_path / key).stat().st_size == 25_000_000
    oversized = new_key()
    with pytest.raises(PdfValidationError) as error:
        await storage.put(oversized, sized(PDF_MAX_BYTES + 1))
    assert error.value.code is PdfErrorCode.TOO_LARGE
    assert not await storage.exists(oversized)
    assert not list(tmp_path.rglob("*.part"))


@pytest.mark.parametrize("data", [b"", b"%PD", b"invalid"])
async def test_invalid_signature_never_published(tmp_path: Path, data: bytes) -> None:
    storage = LocalDocumentStorage(tmp_path)
    with pytest.raises(PdfValidationError) as error:
        await storage.put(new_key(), chunks(data))
    assert error.value.code is PdfErrorCode.INVALID_SIGNATURE
    assert not any(path.is_file() for path in tmp_path.rglob("*"))


async def test_validation_accepts_200_pages_and_mixed_content() -> None:
    validator = PdfValidator()
    await validator.validate(chunks(pdf(pages=200)))


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("malformed", PdfErrorCode.MALFORMED),
        ("encrypted", PdfErrorCode.ENCRYPTED),
        ("image-only", PdfErrorCode.NO_TEXT),
        ("page-limit", PdfErrorCode.PAGE_LIMIT),
        ("no-pages", PdfErrorCode.NO_TEXT),
        ("empty", PdfErrorCode.INVALID_SIGNATURE),
    ],
)
async def test_validation_rejects_unsupported_sources(
    kind: str, expected: PdfErrorCode
) -> None:
    data = {
        "malformed": lambda: b"%PDF-1.7\ninvalid",
        "encrypted": lambda: pdf(encrypted=True),
        "image-only": lambda: pdf(image_only=True),
        "page-limit": lambda: pdf(pages=201),
        "no-pages": lambda: pdf(pages=0),
        "empty": bytes,
    }[kind]()
    with pytest.raises(PdfValidationError) as error:
        await PdfValidator().validate(chunks(data))
    assert error.value.code is expected


async def test_keys_and_symlinks_are_rejected(tmp_path: Path) -> None:
    root = tmp_path / "storage"
    root.mkdir()
    external = tmp_path / "outside"
    external.mkdir()
    storage = LocalDocumentStorage(root)
    key = new_key()
    for invalid in (
        "../source.pdf",
        f"/{key}",
        key.replace("/", "\\"),
        key.replace("source.pdf", "../source.pdf"),
    ):
        with pytest.raises(StorageError, match="Invalid document storage key"):
            await storage.put(invalid, chunks(pdf()))
        with pytest.raises(StorageError, match="Invalid document storage key"):
            await storage.exists(invalid)

    tenants = root / "tenants"
    tenants.symlink_to(external, target_is_directory=True)
    with pytest.raises(StorageError):
        await storage.put(key, chunks(pdf()))
    assert not list(external.iterdir())
    tenants.unlink()

    outside_file = external / "source.pdf"
    outside_file.write_bytes(b"untouched")
    link = root / key
    link.parent.mkdir(parents=True)
    link.symlink_to(outside_file)
    with pytest.raises(StorageError):
        async with storage.open(key):
            pytest.fail("symlink target was opened")
    with pytest.raises(StorageError):
        await storage.exists(key)
    with pytest.raises(StorageError):
        await storage.delete(key)
    with pytest.raises(StorageObjectExists):
        await storage.put(key, chunks(pdf()))
    assert outside_file.read_bytes() == b"untouched"
    assert link.is_symlink()
    assert not list(root.rglob("*.part"))


async def test_duplicate_and_concurrent_writes_preserve_the_winner(
    tmp_path: Path,
) -> None:
    storage = LocalDocumentStorage(tmp_path)
    key = new_key()
    data = pdf()
    second = data.replace(b"Synthetic text", b"Alternate text")
    assert second != data
    barrier = asyncio.Barrier(2)

    async def write(value: bytes) -> bytes | None:
        async def upload() -> AsyncIterator[bytes]:
            yield value
            await barrier.wait()

        try:
            return (await storage.put(key, upload())).checksum
        except StorageObjectExists:
            return None

    outcomes = await asyncio.gather(write(data), write(second))
    assert outcomes.count(None) == 1
    with pytest.raises(StorageObjectExists):
        await storage.put(key, chunks(data))
    async with storage.open(key) as source:
        winner = b"".join([chunk async for chunk in source])
    assert winner in (data, second)
    assert sha256(winner).digest() in outcomes
    assert not list(tmp_path.rglob("*.part"))


async def test_interrupted_and_cancelled_writes_clean_up(tmp_path: Path) -> None:
    storage = LocalDocumentStorage(tmp_path)
    key = new_key()

    async def interrupted() -> AsyncIterator[bytes]:
        yield b"%PDF-1.7"
        raise RuntimeError("synthetic interruption")

    with pytest.raises(RuntimeError, match="synthetic interruption"):
        await storage.put(key, interrupted())
    assert not await storage.exists(key)
    assert not list(tmp_path.rglob("*.part"))

    blocked = asyncio.Event()

    async def cancelled() -> AsyncIterator[bytes]:
        yield b"%PDF-1.7"
        blocked.set()
        await sleep_forever()

    async with create_task_group() as group:
        group.start_soon(storage.put, key, cancelled())
        await blocked.wait()
        assert not await storage.exists(key)
        group.cancel_scope.cancel()
    assert not await storage.exists(key)
    assert not list(tmp_path.rglob("*.part"))


async def test_direct_cancellation_waits_for_staging_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = LocalDocumentStorage(tmp_path)
    key = new_key()
    loop = asyncio.get_running_loop()
    staged = asyncio.Event()
    release = Event()
    original = storage._stage

    def stage(resources: ExitStack, parts: list[str]) -> tuple[int, str, BinaryIO]:
        result = original(resources, parts)
        loop.call_soon_threadsafe(staged.set)
        if not release.wait(timeout=5):
            raise RuntimeError("staging test did not release the worker")
        return result

    monkeypatch.setattr(storage, "_stage", stage)
    task = asyncio.create_task(storage.put(key, chunks(pdf())))
    try:
        await asyncio.wait_for(staged.wait(), timeout=5)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not await storage.exists(key)
    assert not list(tmp_path.rglob("*.part"))


async def test_storage_root_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DOCUMENT_STORAGE_ROOT", str(tmp_path))
    assert Settings().document_storage_root == tmp_path
    monkeypatch.setenv("DOCUMENT_STORAGE_ROOT", "relative")
    with pytest.raises(ValueError, match="must be an absolute directory"):
        Settings()
