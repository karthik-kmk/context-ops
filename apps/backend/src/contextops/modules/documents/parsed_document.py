from dataclasses import dataclass
from enum import StrEnum
from typing import Literal


class ParseUnavailableCode(StrEnum):
    MODEL_UNAVAILABLE = "PARSER_MODEL_UNAVAILABLE"
    TIMEOUT = "PARSER_TIMEOUT"
    RESOURCE_LIMIT = "PARSER_RESOURCE_LIMIT"
    INFRASTRUCTURE = "PARSER_UNAVAILABLE"


class ParserUnavailable(RuntimeError):
    """Parsing could not complete because of a transient runtime failure."""

    def __init__(self, code: ParseUnavailableCode) -> None:
        self.code = code
        super().__init__(code.value)


@dataclass(frozen=True, slots=True)
class BlockContext:
    section_path: tuple[str, ...]
    # One-based source pages in document order. Empty means unknown provenance.
    pages: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class Heading:
    context: BlockContext
    text: str
    level: int
    kind: Literal["heading"] = "heading"


@dataclass(frozen=True, slots=True)
class Paragraph:
    context: BlockContext
    text: str
    kind: Literal["paragraph"] = "paragraph"


@dataclass(frozen=True, slots=True)
class ListItem:
    context: BlockContext
    text: str
    depth: int
    ordered: bool
    marker: str | None
    kind: Literal["list_item"] = "list_item"


@dataclass(frozen=True, slots=True)
class TableCell:
    text: str
    # Zero-based grid coordinates with exclusive end offsets, including spans.
    row_start: int
    row_end: int
    column_start: int
    column_end: int
    column_header: bool
    row_header: bool
    row_section: bool


@dataclass(frozen=True, slots=True)
class Table:
    context: BlockContext
    row_count: int
    column_count: int
    cells: tuple[TableCell, ...]
    kind: Literal["table"] = "table"


type DocumentBlock = Heading | Paragraph | ListItem | Table


@dataclass(frozen=True, slots=True)
class ParsedDocument:
    page_count: int
    # The tuple order is source reading order.
    blocks: tuple[DocumentBlock, ...]
