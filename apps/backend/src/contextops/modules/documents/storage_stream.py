import asyncio
from collections.abc import AsyncIterable, Callable
from contextlib import suppress
from hashlib import sha256
from typing import BinaryIO

from anyio import CancelScope, to_thread

from .storage import PDF_MAX_BYTES, PdfErrorCode, PdfValidationError, StoredSource

_SIGNATURE = b"%PDF-"


async def run_file_operation[Result, *Args](
    operation: Callable[[*Args], Result], *args: *Args
) -> Result:
    # A cancelled asyncio task must join the worker before closing its files.
    task = asyncio.create_task(to_thread.run_sync(operation, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        with CancelScope(shield=True), suppress(Exception):
            await asyncio.shield(task)
        raise


async def write_pdf(file: BinaryIO, chunks: AsyncIterable[bytes]) -> StoredSource:
    """Copy a bounded PDF stream and check its signature incrementally."""
    byte_count = 0
    digest = sha256()
    prefix = b""

    def write_chunk(chunk: bytes) -> None:
        file.write(chunk)
        digest.update(chunk)

    async for chunk in chunks:
        if not chunk:
            continue
        byte_count += len(chunk)
        if byte_count > PDF_MAX_BYTES:
            raise PdfValidationError(PdfErrorCode.TOO_LARGE)
        if len(prefix) < len(_SIGNATURE):
            prefix += chunk[: len(_SIGNATURE) - len(prefix)]
            if not _SIGNATURE.startswith(prefix):
                raise PdfValidationError(PdfErrorCode.INVALID_SIGNATURE)
        await run_file_operation(write_chunk, chunk)
    if prefix != _SIGNATURE:
        raise PdfValidationError(PdfErrorCode.INVALID_SIGNATURE)
    return StoredSource(byte_count, digest.digest())
