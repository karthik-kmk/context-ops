import os
import re
from pathlib import Path

import pytest

from contextops.modules.documents.bge_tokenizer import BgeTokenizer
from contextops.modules.documents.chunking import ChunkingError, DocumentChunker
from contextops.modules.documents.parsed_document import (
    BlockContext,
    Heading,
    ListItem,
    Paragraph,
    ParsedDocument,
    Table,
    TableCell,
)


class FakeTokenizer:
    def count(self, text: str, *, special_tokens: bool = False) -> int:
        return len(self.offsets(text)) + 2 * special_tokens

    def offsets(self, text: str) -> tuple[tuple[int, int], ...]:
        return tuple(match.span() for match in re.finditer(r"\S+", text))


class CharacterTokenizer(FakeTokenizer):
    def offsets(self, text: str) -> tuple[tuple[int, int], ...]:
        return tuple((i, i + 1) for i, char in enumerate(text) if not char.isspace())


def test_empty_input_and_invalid_budgets():
    assert DocumentChunker(FakeTokenizer()).chunk(ParsedDocument(1, ())) == ()
    assert (
        DocumentChunker(FakeTokenizer()).chunk(
            ParsedDocument(1, (Paragraph(BlockContext((), ()), " \n "),))
        )
        == ()
    )
    with pytest.raises(ChunkingError):
        DocumentChunker(FakeTokenizer(), target_tokens=48, overlap_tokens=48)
    with pytest.raises(ChunkingError):
        DocumentChunker(FakeTokenizer(), max_tokens=513)
    with pytest.raises(ChunkingError, match="Special tokens"):
        DocumentChunker(
            FakeTokenizer(), target_tokens=2, overlap_tokens=0, max_tokens=2
        )
    with pytest.raises(ChunkingError):
        DocumentChunker(FakeTokenizer()).chunk(
            ParsedDocument(1, (Paragraph(BlockContext((), (0,)), "bad"),))
        )


def test_structure_order_sections_and_provenance():
    document = ParsedDocument(
        4,
        (
            Heading(BlockContext((), (1,)), "Manual", 0),
            Heading(BlockContext(("Manual",), (1,)), "Receiving", 1),
            Paragraph(
                BlockContext(("Manual", "Receiving"), (3, 1, 3)), "Count supplies."
            ),
            ListItem(
                BlockContext(("Manual", "Receiving"), ()), "Review order", 0, False, "•"
            ),
            ListItem(
                BlockContext(("Manual", "Receiving"), ()),
                "Validate quantity",
                1,
                True,
                "2.",
            ),
            Heading(BlockContext(("Manual",), ()), "Shipping", 1),
            Paragraph(BlockContext(("Manual", "Shipping"), (4,)), "Record shipments."),
        ),
    )
    tokenizer = FakeTokenizer()
    chunker = DocumentChunker(tokenizer)
    chunks = chunker.chunk(document)
    assert chunks == chunker.chunk(document)
    assert [c.position for c in chunks] == [0, 1, 2]
    assert chunks[1].section_path == ("Manual", "Receiving")
    assert chunks[1].section_heading == "Receiving"
    assert chunks[1].source_blocks == (1, 2, 3, 4)
    assert chunks[1].page_references == (1, 3)
    assert "\n  2. Validate quantity" in chunks[1].content
    assert chunks[2].source_blocks == (5, 6) and chunks[2].page_references == (4,)
    assert "quantity" not in chunks[2].content


def test_exact_hard_limit_includes_special_tokens():
    tokenizer = FakeTokenizer()
    paragraph = Paragraph(BlockContext((), ()), " ".join(["word"] * 6))
    result = DocumentChunker(
        tokenizer, target_tokens=6, overlap_tokens=0, max_tokens=8
    ).chunk(ParsedDocument(1, (paragraph,)))
    assert len(result) == 1
    assert result[0].token_count == 6
    assert result[0].embedding_input_token_count == 8
    assert result[0].page_references == ()


def test_long_heading_and_unicode_text_preserve_content():
    tokenizer = CharacterTokenizer()
    heading = "節" * 1001
    text = "🍎é東京" * 211
    section = BlockContext((heading,), (2,))
    document = ParsedDocument(
        2, (Heading(BlockContext((), (1,)), heading, 1), Paragraph(section, text))
    )
    chunks = DocumentChunker(
        tokenizer, target_tokens=75, overlap_tokens=0, max_tokens=100
    ).chunk(document)
    assert "".join(c.content for c in chunks) == heading + text
    assert all(c.section_path == (heading,) for c in chunks)
    assert all(c.embedding_input_token_count <= 100 for c in chunks)
    assert all(c.page_references for c in chunks)


def test_overlap_keeps_page_and_block_references_and_adds_fresh_content():
    tokenizer = FakeTokenizer()
    context = BlockContext((), (1,))
    paragraphs = (
        Paragraph(context, "a b c d"),
        Paragraph(BlockContext((), (2, 3)), "e f g h"),
        Paragraph(BlockContext(("new",), (4,)), "other words"),
    )
    a, b, c = DocumentChunker(tokenizer, target_tokens=6, overlap_tokens=2).chunk(
        ParsedDocument(4, paragraphs)
    )
    assert a.content == "a b c d"
    assert b.content == "c d\n\ne f g h"
    assert b.source_blocks == (0, 1)
    assert b.page_references == (1, 2, 3)
    assert c.content == "other words"


def test_oversized_table_repeats_headers_and_preserves_cell_text():
    words = [f"value{i}" for i in range(61)]
    table = Table(
        BlockContext(("Inventory",), (2, 3)),
        2,
        2,
        (
            TableCell("Item", 0, 1, 0, 1, True, False, False),
            TableCell("Quantity", 0, 1, 1, 2, True, False, False),
            TableCell("Bolts", 1, 2, 0, 1, False, True, False),
            TableCell(" ".join(words), 1, 2, 1, 2, False, False, False),
        ),
    )
    result = DocumentChunker(FakeTokenizer(), target_tokens=20, overlap_tokens=0).chunk(
        ParsedDocument(3, (table,))
    )
    assert len(result) > 2
    assert all("R1C2: Quantity" in c.embedding_input for c in result)
    assert all(c.source_blocks == (0,) and c.page_references == (2, 3) for c in result)
    assert [w for c in result for w in re.findall(r"value\d+", c.content)] == words


@pytest.mark.skipif(
    not os.getenv("CONTEXTOPS_BGE_TOKENIZER"),
    reason="requires explicitly provisioned tokenizer.json",
)
def test_real_bge_tokenizer_boundary_and_source_coverage():
    tokenizer = BgeTokenizer(Path(os.environ["CONTEXTOPS_BGE_TOKENIZER"]))
    assert tokenizer.count("test", special_tokens=True) == tokenizer.count("test") + 2
    assert tokenizer.count("test " * 510, special_tokens=True) == 512
    assert tokenizer.count("test " * 511, special_tokens=True) == 513
    words = [f"marker{i}" for i in range(1100)]
    section = ("Inventory " * 200,)
    context = BlockContext(section, (1, 2))
    document = ParsedDocument(2, (Paragraph(context, " ".join(words)),))
    chunks = DocumentChunker(tokenizer, overlap_tokens=0).chunk(document)
    assert len(chunks) > 1
    assert [m for c in chunks for m in re.findall(r"marker\d+", c.content)] == words
    assert all(
        c.embedding_input_token_count
        == tokenizer.count(c.embedding_input, special_tokens=True)
        <= 512
        for c in chunks
    )
    assert all(
        c.section_path == section and c.page_references == (1, 2) for c in chunks
    )

    unicode_text = "Café 東京 🍎 résumé. " * 140
    unicode_document = ParsedDocument(2, (Paragraph(context, unicode_text),))
    unicode_chunks = DocumentChunker(tokenizer, overlap_tokens=0).chunk(
        unicode_document
    )
    assert len(unicode_chunks) > 1
    assert "".join(c.content for c in unicode_chunks) == unicode_text
    assert all(
        0
        < c.embedding_input_token_count
        == tokenizer.count(c.embedding_input, special_tokens=True)
        <= 512
        for c in unicode_chunks
    )

    parsed_fixture = ParsedDocument(
        2,
        (
            Heading(BlockContext((), (1,)), "Inventory", 1),
            ListItem(
                BlockContext(("Inventory",), (1,)), "Check the count.", 1, False, "•"
            ),
            Table(
                BlockContext(("Inventory",), (2,)),
                2,
                2,
                (
                    TableCell("Item", 0, 1, 0, 1, True, False, False),
                    TableCell("Quantity", 0, 1, 1, 2, True, False, False),
                    TableCell("Bolts", 1, 2, 0, 1, False, True, False),
                    TableCell(" ".join(words), 1, 2, 1, 2, False, False, False),
                ),
            ),
        ),
    )
    structured_chunks = DocumentChunker(tokenizer).chunk(parsed_fixture)
    assert structured_chunks[0].source_blocks == (0, 1)
    table_chunks = structured_chunks[1:]
    assert len(table_chunks) > 1
    assert all(
        c.source_blocks == (2,)
        and c.page_references == (2,)
        and "R1C2: Quantity" in c.embedding_input
        for c in table_chunks
    )
    assert all(
        c.embedding_input_token_count
        == tokenizer.count(c.embedding_input, special_tokens=True)
        <= 512
        for c in structured_chunks
    )
