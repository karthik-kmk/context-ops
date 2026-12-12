import sys
from enum import IntEnum
from pathlib import Path
from subprocess import DEVNULL
from tempfile import TemporaryFile

from anyio import CancelScope, CapacityLimiter, fail_after, run_process
from pydantic import TypeAdapter, ValidationError

from .parsed_document import ParsedDocument, ParserUnavailable, ParseUnavailableCode
from .pdf_validation import check_spooled_pdf
from .pdf_worker import PdfCheck
from .storage import (
    DocumentStorage,
    PdfErrorCode,
    PdfValidationError,
    StorageError,
    StoredSource,
)
from .storage_stream import run_file_operation, write_pdf

MAX_OUTPUT_BYTES = 16 * 1024 * 1024
PARSE_TIMEOUT_SECONDS = 120
PARSER_MODULE = "contextops.modules.documents.docling_worker"
PARSED_DOCUMENT = TypeAdapter(ParsedDocument)

_PDF_ERRORS: dict[int, PdfErrorCode] = {
    PdfCheck.MALFORMED: PdfErrorCode.MALFORMED,
    PdfCheck.ENCRYPTED: PdfErrorCode.ENCRYPTED,
    PdfCheck.PAGE_LIMIT: PdfErrorCode.PAGE_LIMIT,
    PdfCheck.NO_TEXT: PdfErrorCode.NO_TEXT,
}


class ParseExit(IntEnum):
    OK = 0
    INVALID = 20
    EMPTY = 21
    MODEL_UNAVAILABLE = 22
    RESOURCE_LIMIT = 23
    TIMEOUT = 24
    INFRASTRUCTURE = 25


_PARSER_ERRORS: dict[int, ParseUnavailableCode] = {
    ParseExit.MODEL_UNAVAILABLE: ParseUnavailableCode.MODEL_UNAVAILABLE,
    ParseExit.TIMEOUT: ParseUnavailableCode.TIMEOUT,
    ParseExit.RESOURCE_LIMIT: ParseUnavailableCode.RESOURCE_LIMIT,
}


class DoclingParser:
    def __init__(
        self,
        storage: DocumentStorage,
        artifacts_path: Path,
        *,
        timeout: float = PARSE_TIMEOUT_SECONDS,
    ) -> None:
        if not artifacts_path.is_absolute():
            raise ValueError("Parser model directory must be absolute")
        if not 0 < timeout <= PARSE_TIMEOUT_SECONDS:
            raise ValueError(
                "Parser timeout must be positive and within the hard limit"
            )
        self._storage = storage
        self._artifacts_path = artifacts_path
        self._timeout = timeout
        self._slots = CapacityLimiter(1)

    async def parse(
        self, storage_key: str, *, expected_source: StoredSource | None = None
    ) -> ParsedDocument:
        async with self._slots:
            try:
                return await self._parse(storage_key, expected_source)
            except TimeoutError:
                raise ParserUnavailable(ParseUnavailableCode.TIMEOUT) from None
            except (OSError, StorageError, ValidationError):
                raise ParserUnavailable(ParseUnavailableCode.INFRASTRUCTURE) from None

    async def _parse(
        self, storage_key: str, expected_source: StoredSource | None
    ) -> ParsedDocument:
        # Both files are anonymous, private, and owned by the parent.
        with TemporaryFile() as source, TemporaryFile() as output:
            async with self._storage.open(storage_key) as chunks:
                stored = await write_pdf(source, chunks)
            if expected_source is not None and stored != expected_source:
                raise PdfValidationError(PdfErrorCode.SOURCE_MISMATCH)
            checked = await check_spooled_pdf(source)
            if checked in _PDF_ERRORS:
                raise PdfValidationError(_PDF_ERRORS[checked])
            if checked == PdfCheck.RESOURCE_LIMIT or checked < 0:
                raise ParserUnavailable(ParseUnavailableCode.RESOURCE_LIMIT)
            if checked != PdfCheck.VALID:
                raise ParserUnavailable(ParseUnavailableCode.INFRASTRUCTURE)
            await run_file_operation(source.seek, 0)
            with fail_after(self._timeout):
                result = await run_process(
                    [
                        sys.executable,
                        "-I",
                        "-m",
                        PARSER_MODULE,
                        str(self._artifacts_path),
                    ],
                    stdin=source,
                    stdout=output,
                    stderr=DEVNULL,
                    env={
                        "HF_HUB_OFFLINE": "1",
                        "TRANSFORMERS_OFFLINE": "1",
                        "HF_HUB_DISABLE_TELEMETRY": "1",
                        "DO_NOT_TRACK": "1",
                        "OMP_NUM_THREADS": "2",
                        "MKL_NUM_THREADS": "2",
                        "OPENBLAS_NUM_THREADS": "2",
                        "TOKENIZERS_PARALLELISM": "false",
                    },
                    check=False,
                )
            _check_result(result.returncode)
            with CancelScope(shield=True):
                await run_file_operation(output.seek, 0)
                payload = await run_file_operation(output.read, MAX_OUTPUT_BYTES + 1)
            if len(payload) > MAX_OUTPUT_BYTES:
                raise ParserUnavailable(ParseUnavailableCode.RESOURCE_LIMIT)
            return PARSED_DOCUMENT.validate_json(payload, strict=True)


def _check_result(code: int) -> None:
    if code == ParseExit.OK:
        return
    if code == ParseExit.INVALID:
        raise PdfValidationError(PdfErrorCode.MALFORMED)
    if code == ParseExit.EMPTY:
        raise PdfValidationError(PdfErrorCode.NO_TEXT)
    if code < 0:
        raise ParserUnavailable(ParseUnavailableCode.RESOURCE_LIMIT)
    raise ParserUnavailable(
        _PARSER_ERRORS.get(code, ParseUnavailableCode.INFRASTRUCTURE)
    )
