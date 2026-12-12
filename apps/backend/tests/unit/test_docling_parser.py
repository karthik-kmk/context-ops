import asyncio
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import BinaryIO

import pytest
from anyio import fail_after, run_process
from pypdf import PdfWriter
from pypdf.generic import (
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
)

from contextops.modules.documents import docling_parser
from contextops.modules.documents.docling_normalize import normalize
from contextops.modules.documents.docling_parser import DoclingParser
from contextops.modules.documents.parsed_document import (
    Heading,
    ListItem,
    Paragraph,
    ParserUnavailable,
    ParseUnavailableCode,
    Table,
)
from contextops.modules.documents.storage import PdfErrorCode, PdfValidationError

LINUX_ONLY = pytest.mark.skipif(sys.platform != "linux", reason="Linux parser sandbox")


class FixtureStorage:
    def __init__(self, pdf: bytes) -> None:
        self.pdf = pdf
        self.opened = False

    @asynccontextmanager
    async def open(self, key: str) -> AsyncIterator[AsyncIterator[bytes]]:
        assert key == "fixture"
        self.opened = True
        try:
            yield self._chunks()
        finally:
            self.opened = False

    async def _chunks(self) -> AsyncIterator[bytes]:
        for start in range(0, len(self.pdf), 8192):
            yield self.pdf[start : start + 8192]


def _line(text: str, x: int, y: int, *, size: int = 12, bold: bool = False) -> str:
    return f"BT /{'F2' if bold else 'F1'} {size} Tf 1 0 0 1 {x} {y} Tm ({text}) Tj ET"


def _page(writer: PdfWriter, lines: list[str], *, image: bool = False) -> None:
    page = writer.add_blank_page(width=612, height=792)
    fonts = DictionaryObject()
    for key, font_name in (("F1", "Helvetica"), ("F2", "Helvetica-Bold")):
        fonts[NameObject(f"/{key}")] = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject(f"/{font_name}"),
                NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
            }
        )
    resources = DictionaryObject({NameObject("/Font"): fonts})
    if image:
        raster = DecodedStreamObject()
        raster.update(
            {
                NameObject("/Type"): NameObject("/XObject"),
                NameObject("/Subtype"): NameObject("/Image"),
                NameObject("/Width"): NumberObject(2),
                NameObject("/Height"): NumberObject(2),
                NameObject("/ColorSpace"): NameObject("/DeviceRGB"),
                NameObject("/BitsPerComponent"): NumberObject(8),
            }
        )
        raster.set_data(bytes([20, 100, 150] * 4))
        resources[NameObject("/XObject")] = DictionaryObject(
            {NameObject("/Im1"): writer._add_object(raster)}
        )
        lines = [*lines, "q 96 0 0 96 72 350 cm /Im1 Do Q"]
    page[NameObject("/Resources")] = resources
    content = DecodedStreamObject()
    content.set_data("\n".join(lines).encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(content)


def fixture_pdf(mode: str = "document") -> bytes:
    writer = PdfWriter()
    if mode == "blank":
        writer.add_blank_page(width=612, height=792)
    elif mode == "image":
        _page(writer, [], image=True)
    elif mode == "over-pages":
        for _ in range(201):
            writer.add_blank_page(width=612, height=792)
    else:
        _page(
            writer,
            [
                _line("1. Warehouse procedures", 72, 700, size=18, bold=True),
                _line(
                    "Inspect all shipments before moving them to the warehouse.",
                    72,
                    665,
                ),
                _line(r"\225  Review the inventory record.", 96, 623),
                _line(
                    r"\225  Check the delivery address against the shipment.", 96, 605
                ),
                _line(r"\225  File the signed receipt.", 96, 587),
                _line(
                    r"\225  Notify the warehouse supervisor of any discrepancy.",
                    96,
                    569,
                ),
                _line("1.1 Receiving instructions", 72, 511, size=14, bold=True),
                _line("Place fragile supplies on a separate cart.", 72, 480),
            ],
        )
        _page(
            writer,
            [
                _line("2. Inventory counts", 72, 700, size=18, bold=True),
                _line(
                    "The table records quantities for the two sample items.", 72, 665
                ),
                "0.89 g 72 588 420 26 re f 0 g",
                "1.5 w 72 614 m 492 614 l S 72 588 m 492 588 l S",
                "0.5 w 72 536 m 492 536 l S",
                _line("Item", 82, 596, bold=True),
                _line("Quantity", 250, 596, bold=True),
                _line("Location", 376, 596, bold=True),
                _line("Bolts", 82, 570),
                _line("18", 250, 570),
                _line("Shelf A", 376, 570),
                _line("Washers", 82, 544),
                _line("24", 250, 544),
                _line("Shelf B", 376, 544),
            ],
            image=True,
        )
    if mode == "encrypted":
        writer.encrypt("fixture-password")
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def test_normalization_preserves_hierarchy_spans_and_missing_provenance() -> None:
    def block(
        label: str, pages: tuple[int, ...] = (), **fields: object
    ) -> SimpleNamespace:
        return SimpleNamespace(
            label=label,
            prov=[SimpleNamespace(page_no=page) for page in pages],
            **fields,
        )

    outer = SimpleNamespace(label="list", parent=None)
    inner = SimpleNamespace(
        label="list",
        parent=SimpleNamespace(cref="outer", resolve=lambda _: outer),
    )
    cell = SimpleNamespace(
        text=" Units ",
        start_row_offset_idx=0,
        end_row_offset_idx=1,
        start_col_offset_idx=0,
        end_col_offset_idx=2,
        column_header=True,
        row_header=False,
        row_section=False,
    )
    items = [
        block("title", (1,), text="Guide"),
        block("section_header", (1,), text="Inventory", level=1),
        block("section_header", (2,), text="Stockroom", level=2),
        block("text", (2, 1, 2, 0, 99), text="Two-page paragraph"),
        block(
            "list_item",
            text="Nested item",
            enumerated=True,
            marker="1.",
            parent=SimpleNamespace(cref="inner", resolve=lambda _: inner),
        ),
        block(
            "table",
            (2, 3),
            data=SimpleNamespace(num_rows=1, num_cols=2, table_cells=[cell]),
        ),
        block("section_header", (3,), text="Shipping", level=1),
    ]
    doc = SimpleNamespace(iterate_items=lambda: ((item, 0) for item in items))
    parsed = normalize(doc, 3)
    title, section, subsection, paragraph, li, table, next_section = parsed.blocks
    assert isinstance(title, Heading) and title.level == 0
    assert isinstance(section, Heading) and isinstance(subsection, Heading)
    assert isinstance(paragraph, Paragraph)
    assert paragraph.context.section_path == ("Guide", "Inventory", "Stockroom")
    assert paragraph.context.pages == (1, 2)
    assert isinstance(li, ListItem) and li.depth == 1 and li.marker == "1."
    assert li.context.pages == ()
    assert isinstance(table, Table) and table.context.pages == (2, 3)
    assert table.cells[0].column_header and table.cells[0].column_end == 2
    assert next_section.context.section_path == ("Guide",)
    assert (
        docling_parser.PARSED_DOCUMENT.validate_json(
            docling_parser.PARSED_DOCUMENT.dump_json(parsed), strict=True
        )
        == parsed
    )


@LINUX_ONLY
@pytest.mark.parametrize(
    ("mode", "error"),
    [
        ("bad-signature", PdfErrorCode.INVALID_SIGNATURE),
        ("too-large", PdfErrorCode.TOO_LARGE),
        ("malformed", PdfErrorCode.MALFORMED),
        ("encrypted", PdfErrorCode.ENCRYPTED),
        ("image", PdfErrorCode.NO_TEXT),
        ("blank", PdfErrorCode.NO_TEXT),
        ("over-pages", PdfErrorCode.PAGE_LIMIT),
    ],
)
def test_invalid_pdfs_are_permanent(
    tmp_path: Path, mode: str, error: PdfErrorCode
) -> None:
    if mode == "malformed":
        data = b"%PDF-1.7\ninvalid"
    elif mode == "bad-signature":
        data = b"not a PDF"
    elif mode == "too-large":
        data = b"%PDF-" + b"x" * 25_000_000
    else:
        data = fixture_pdf(mode)
    storage = FixtureStorage(data)
    with pytest.raises(PdfValidationError) as exc:
        asyncio.run(DoclingParser(storage, tmp_path).parse("fixture"))
    assert exc.value.code == error
    assert not storage.opened
    assert not list(tmp_path.iterdir())


@LINUX_ONLY
def test_missing_models_are_transient(tmp_path: Path) -> None:
    storage = FixtureStorage(fixture_pdf())
    with pytest.raises(ParserUnavailable) as exc:
        asyncio.run(DoclingParser(storage, tmp_path).parse("fixture"))
    assert exc.value.code == ParseUnavailableCode.MODEL_UNAVAILABLE
    assert not storage.opened
    assert not list(tmp_path.iterdir())


@LINUX_ONLY
@pytest.mark.parametrize("cancel", [False, True])
def test_slow_child_is_reaped_on_timeout_or_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel: bool
) -> None:
    pid_file = tmp_path / "fixture.pid"
    files: list[BinaryIO] = []

    async def slow_process(command, **kwargs):
        files.extend((kwargs["stdin"], kwargs["stdout"]))
        return await run_process(
            [
                command[0],
                "-I",
                "-c",
                "import os, sys, time; "
                "open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(60)",
                str(pid_file),
            ],
            **kwargs,
        )

    monkeypatch.setattr(docling_parser, "run_process", slow_process)
    storage = FixtureStorage(fixture_pdf())
    parser = DoclingParser(storage, tmp_path, timeout=10 if cancel else 1)

    async def exercise() -> None:
        task = asyncio.create_task(parser.parse("fixture"))
        with fail_after(5):
            while not pid_file.exists() or not pid_file.stat().st_size:
                await asyncio.sleep(0.01)
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            with pytest.raises(ParserUnavailable) as exc:
                await task
            assert exc.value.code == ParseUnavailableCode.TIMEOUT

    asyncio.run(exercise())
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)
    assert len(files) == 2 and all(file.closed for file in files)
    assert not storage.opened


@LINUX_ONLY
@pytest.mark.skipif(
    not os.getenv("CONTEXTOPS_DOC_PARSER_MODELS"),
    reason="requires explicitly provisioned weights",
)
def test_offline_docling_smoke() -> None:
    import resource
    from time import perf_counter

    storage = FixtureStorage(fixture_pdf())
    started = perf_counter()
    result = asyncio.run(
        DoclingParser(storage, Path(os.environ["CONTEXTOPS_DOC_PARSER_MODELS"])).parse(
            "fixture"
        )
    )
    print(
        f"Docling smoke time {perf_counter() - started:.2f}s, peak child RSS "
        f"{resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024:.0f} MiB"
    )
    assert result.page_count == 2
    texts = [getattr(block, "text", "") for block in result.blocks]
    heading = next(
        block
        for block in result.blocks
        if isinstance(block, Heading) and "Warehouse" in block.text
    )
    assert heading.context.pages == (1,)
    assert texts.index(heading.text) < next(
        i for i, text in enumerate(texts) if "Inspect all shipments" in text
    )
    assert any(
        isinstance(block, ListItem) and "inventory record" in block.text
        for block in result.blocks
    ), result.blocks
    table = next(block for block in result.blocks if isinstance(block, Table))
    assert table.context.pages == (2,)
    assert any(
        cell.column_header and cell.text == "Quantity" for cell in table.cells
    ), table
    assert (
        next(cell for cell in table.cells if cell.text == "18").column_start
        == next(cell for cell in table.cells if cell.text == "Quantity").column_start
    )
