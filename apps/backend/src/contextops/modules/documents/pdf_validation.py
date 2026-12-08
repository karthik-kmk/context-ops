import sys
from collections.abc import AsyncIterable
from subprocess import DEVNULL
from tempfile import TemporaryFile

from anyio import CancelScope, CapacityLimiter, fail_after, run_process, to_thread

from .pdf_worker import PdfCheck
from .storage import PdfErrorCode, PdfValidationError
from .storage_stream import run_file_operation, write_pdf

# Exit status codes from pdf_worker. Unrecognized exits include CPU-limit kills.
_PARSER_ERRORS: dict[int, PdfErrorCode] = {
    PdfCheck.ENCRYPTED: PdfErrorCode.ENCRYPTED,
    PdfCheck.PAGE_LIMIT: PdfErrorCode.PAGE_LIMIT,
    PdfCheck.NO_TEXT: PdfErrorCode.NO_TEXT,
}


class PdfValidator:
    """Validate bounded, seekable PDF input in an isolated child process."""

    def __init__(self) -> None:
        self._slots = CapacityLimiter(2)

    async def validate(self, chunks: AsyncIterable[bytes]) -> None:
        async with self._slots:
            with CancelScope(shield=True):
                spool = await to_thread.run_sync(TemporaryFile)
            try:
                await write_pdf(spool, chunks)
                await run_file_operation(spool.seek, 0)
                with fail_after(10):
                    result = await run_process(
                        [
                            sys.executable,
                            "-I",
                            "-m",
                            "contextops.modules.documents.pdf_worker",
                        ],
                        stdin=spool,
                        stdout=DEVNULL,
                        stderr=DEVNULL,
                        env={},
                        check=False,
                    )
            except (OSError, TimeoutError):
                raise PdfValidationError(PdfErrorCode.MALFORMED) from None
            finally:
                with CancelScope(shield=True):
                    await to_thread.run_sync(spool.close)
            if result.returncode != PdfCheck.VALID:
                raise PdfValidationError(
                    _PARSER_ERRORS.get(result.returncode, PdfErrorCode.MALFORMED)
                )
