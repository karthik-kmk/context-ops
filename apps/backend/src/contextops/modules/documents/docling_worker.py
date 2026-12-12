import errno
import resource
import sys
from io import BytesIO
from pathlib import Path
from typing import Any

from .docling_normalize import normalize
from .docling_parser import (
    MAX_OUTPUT_BYTES,
    PARSE_TIMEOUT_SECONDS,
    PARSED_DOCUMENT,
    ParseExit,
)
from .parsed_document import Table
from .storage import PDF_MAX_BYTES, PDF_MAX_PAGES

MEMORY_BYTES = 4 * 1024**3
CPU_SECONDS = 180

_LAYOUT_DIRECTORY = "docling-project--docling-layout-heron"
_TABLE_DIRECTORY = (
    "docling-project--docling-models/model_artifacts/tableformer/accurate"
)
_MODEL_FILES = (
    f"{_LAYOUT_DIRECTORY}/config.json",
    f"{_LAYOUT_DIRECTORY}/preprocessor_config.json",
    f"{_LAYOUT_DIRECTORY}/model.safetensors",
    f"{_TABLE_DIRECTORY}/tm_config.json",
    f"{_TABLE_DIRECTORY}/tableformer_accurate.safetensors",
)


def _deny_network(event: str, args: tuple[object, ...]) -> None:
    if event in {
        "socket.connect",
        "socket.getaddrinfo",
        "socket.gethostbyname",
        "socket.sendto",
    }:
        raise PermissionError("PDF parsing is offline")


def _converter(artifacts_path: Path, pdf_format: Any) -> Any:
    from docling.datamodel.accelerator_options import (  # type: ignore[import-not-found]
        AcceleratorDevice,
        AcceleratorOptions,
    )
    from docling.datamodel.pipeline_options import (  # type: ignore[import-not-found]
        HeadingHierarchyOptions,
        PdfPipelineOptions,
        TableFormerMode,
        TableStructureOptions,
    )
    from docling.document_converter import (  # type: ignore[import-not-found]
        DocumentConverter,
        PdfFormatOption,
    )

    options = PdfPipelineOptions(
        artifacts_path=artifacts_path,
        accelerator_options=AcceleratorOptions(
            device=AcceleratorDevice.CPU, num_threads=2
        ),
        do_ocr=False,
        enable_remote_services=False,
        allow_external_plugins=False,
        do_table_structure=True,
        table_structure_options=TableStructureOptions(
            mode=TableFormerMode.ACCURATE, do_cell_matching=True
        ),
        extract_form_fields=False,
        do_picture_classification=False,
        do_picture_description=False,
        do_code_enrichment=False,
        do_formula_enrichment=False,
        heading_hierarchy_options=HeadingHierarchyOptions(enabled=True),
        layout_batch_size=1,
        table_batch_size=1,
        queue_max_size=2,
        document_timeout=PARSE_TIMEOUT_SECONDS,
    )
    return DocumentConverter(
        allowed_formats=[pdf_format],
        format_options={pdf_format: PdfFormatOption(pipeline_options=options)},
    )


def _parse(artifacts_path: Path) -> ParseExit:
    if any(not (artifacts_path / file).is_file() for file in _MODEL_FILES):
        return ParseExit.MODEL_UNAVAILABLE
    source = sys.stdin.buffer.read(PDF_MAX_BYTES + 1)
    if len(source) > PDF_MAX_BYTES:
        return ParseExit.INVALID
    try:
        from docling.datamodel.base_models import (  # type: ignore[import-not-found]
            ConversionStatus,
            DocumentStream,
            InputFormat,
        )

        converter = _converter(artifacts_path, InputFormat.PDF)
        converter.initialize_pipeline(InputFormat.PDF)
    except MemoryError:
        return ParseExit.RESOURCE_LIMIT
    except Exception:
        return ParseExit.MODEL_UNAVAILABLE
    result = converter.convert(
        DocumentStream(name="source.pdf", stream=BytesIO(source)),
        raises_on_error=False,
        max_num_pages=PDF_MAX_PAGES,
        max_file_size=PDF_MAX_BYTES,
    )
    if result.status != ConversionStatus.SUCCESS:
        if result.has_timeout_errors():
            return ParseExit.TIMEOUT
        if result.has_inference_errors():
            return ParseExit.INFRASTRUCTURE
        return ParseExit.INVALID
    page_count = result.input.page_count
    if not 1 <= page_count <= PDF_MAX_PAGES:
        return ParseExit.INVALID
    parsed = normalize(result.document, page_count)
    if not any(
        any(cell.text for cell in block.cells)
        if isinstance(block, Table)
        else block.text
        for block in parsed.blocks
    ):
        return ParseExit.EMPTY
    payload = PARSED_DOCUMENT.dump_json(parsed)
    if len(payload) > MAX_OUTPUT_BYTES:
        return ParseExit.RESOURCE_LIMIT
    sys.stdout.buffer.write(payload)
    return ParseExit.OK


def main() -> ParseExit:
    try:
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_BYTES, MEMORY_BYTES))
        resource.setrlimit(resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS))
        resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_OUTPUT_BYTES, MAX_OUTPUT_BYTES))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        sys.addaudithook(_deny_network)
        return _parse(Path(sys.argv[1]))
    except MemoryError:
        return ParseExit.RESOURCE_LIMIT
    except OSError as error:
        if error.errno in (errno.ENOMEM, errno.EFBIG):
            return ParseExit.RESOURCE_LIMIT
        return ParseExit.INFRASTRUCTURE
    except Exception:
        # The parent receives only fixed classifications. Parser errors can contain PDF text.
        return ParseExit.INFRASTRUCTURE


if __name__ == "__main__":
    sys.exit(main())
