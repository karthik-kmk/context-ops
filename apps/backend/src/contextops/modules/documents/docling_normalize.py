from typing import Any

from .parsed_document import (
    BlockContext,
    DocumentBlock,
    Heading,
    ListItem,
    Paragraph,
    ParsedDocument,
    Table,
    TableCell,
)


def normalize(document: Any, page_count: int) -> ParsedDocument:
    """Map the Docling document tree without converting it through Markdown."""
    blocks: list[DocumentBlock] = []
    sections: list[tuple[int, str]] = []
    for item, _ in document.iterate_items():
        label = str(item.label)
        pages = tuple(
            sorted({p.page_no for p in item.prov if 1 <= p.page_no <= page_count})
        )
        if label == "table":
            context = BlockContext(tuple(name for _, name in sections), pages)
            blocks.append(_table(item, context))
            continue
        text = getattr(item, "text", "").strip()
        if not text:
            continue
        if label in ("title", "section_header"):
            level = 0 if label == "title" else item.level
            while sections and sections[-1][0] >= level:
                sections.pop()
            context = BlockContext(tuple(name for _, name in sections), pages)
            blocks.append(Heading(context, text, level))
            sections.append((level, text))
        else:
            context = BlockContext(tuple(name for _, name in sections), pages)
            if label == "list_item":
                blocks.append(
                    ListItem(
                        context,
                        text,
                        _list_depth(document, item),
                        item.enumerated,
                        item.marker or None,
                    )
                )
            else:
                blocks.append(Paragraph(context, text))
    return ParsedDocument(page_count, tuple(blocks))


def _list_depth(document: Any, item: Any) -> int:
    depth = 0
    parent = item.parent
    seen = set()
    while parent is not None and parent.cref not in seen:
        seen.add(parent.cref)
        node = parent.resolve(document)
        if str(node.label) in ("list", "ordered_list"):
            depth += 1
        parent = node.parent
    return max(0, depth - 1)


def _table(item: Any, context: BlockContext) -> Table:
    data = item.data
    cells = tuple(
        TableCell(
            cell.text.strip(),
            cell.start_row_offset_idx,
            cell.end_row_offset_idx,
            cell.start_col_offset_idx,
            cell.end_col_offset_idx,
            cell.column_header,
            cell.row_header,
            cell.row_section,
        )
        for cell in data.table_cells
    )
    return Table(context, data.num_rows, data.num_cols, cells)
