import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from hashlib import sha256
from itertools import groupby
from typing import Protocol

from .parsed_document import Heading, ListItem, ParsedDocument, Table

MAX_EMBEDDING_TOKENS = 512
MAX_INPUT_CHARS = 16 * 1024 * 1024
MAX_CHUNKS = 32_768
_WINDOW = 4096
_STRUCTURE_BOUNDARY = re.compile(r"(?<=[.!?])\s+|\n")
_WORD_BOUNDARY = re.compile(r"\s+")


class TokenizerPort(Protocol):
    def count(self, text: str, *, special_tokens: bool = False) -> int: ...

    def offsets(self, text: str) -> tuple[tuple[int, int], ...]:
        """Return source character spans for tokens, without special tokens."""
        ...


class ChunkingError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Chunk:
    position: int
    content: str
    section_path: tuple[str, ...]
    section_heading: str
    page_references: tuple[int, ...]
    source_blocks: tuple[int, ...]
    token_count: int
    content_hash: bytes
    embedding_input: str
    embedding_input_token_count: int


@dataclass(frozen=True, slots=True)
class _Piece:
    text: str
    block: int
    pages: tuple[int, ...]
    separator: str = "\n\n"

    def slice(self, start: int, end: int | None = None) -> "_Piece":
        return _Piece(self.text[start:end], self.block, self.pages, self.separator)


def _join(pieces: list[_Piece]) -> str:
    if not pieces:
        return ""
    return pieces[0].text + "".join(
        piece.separator + piece.text for piece in pieces[1:]
    )


class DocumentChunker:
    def __init__(
        self,
        tokenizer: TokenizerPort,
        *,
        target_tokens: int = 384,
        overlap_tokens: int = 48,
        max_tokens: int = MAX_EMBEDDING_TOKENS,
    ) -> None:
        if any(
            type(value) is not int
            for value in (target_tokens, overlap_tokens, max_tokens)
        ):
            raise ChunkingError("Token budgets must be integers")
        if not 0 <= overlap_tokens <= 48 or not overlap_tokens < target_tokens <= 384:
            raise ChunkingError("Invalid content or overlap budget")
        if not target_tokens <= max_tokens <= MAX_EMBEDDING_TOKENS:
            raise ChunkingError("Invalid embedding input budget")
        self._tokenizer = tokenizer
        self._target = target_tokens
        self._overlap = overlap_tokens
        self._max = max_tokens
        if tokenizer.count("", special_tokens=True) >= max_tokens:
            raise ChunkingError("Special tokens exhaust the embedding budget")

    def chunk(self, document: ParsedDocument) -> tuple[Chunk, ...]:
        output: list[Chunk] = []
        group: list[_Piece] = []
        section: tuple[str, ...] = ()
        input_chars = 0
        units = 0
        cell_count = 0

        def add(
            text: str, index: int, pages: tuple[int, ...], separator: str = "\n\n"
        ) -> None:
            nonlocal input_chars, units
            input_chars += len(text)
            units += 1
            if input_chars > MAX_INPUT_CHARS or units > MAX_CHUNKS:
                raise ChunkingError("Document exceeds the chunking work limit")
            if text.strip():
                group.append(_Piece(text, index, pages, separator))

        for index, block in enumerate(document.blocks):
            if index >= MAX_CHUNKS:
                raise ChunkingError("Document exceeds the chunking block limit")
            path = block.context.section_path
            if isinstance(block, Heading):
                path = (*path, block.text)
            if path != section or isinstance(block, (Heading, Table)):
                self._emit(group, section, "", output)
                group.clear()
                if len(path) > 200 or sum(map(len, path)) > MAX_INPUT_CHARS:
                    raise ChunkingError(
                        "Section metadata exceeds the chunking work limit"
                    )
            section = path
            pages = block.context.pages
            if any(not 1 <= page <= document.page_count for page in pages):
                raise ChunkingError("Invalid source page reference")
            if isinstance(block, Table):
                cell_count += len(block.cells)
                if cell_count > MAX_CHUNKS:
                    raise ChunkingError("Table exceeds the chunking work limit")
                cells = sorted(
                    block.cells, key=lambda cell: (cell.row_start, cell.column_start)
                )
                headers: list[str] = []
                for _, row in groupby(cells, key=lambda cell: cell.row_start):
                    entries: list[str] = []
                    row_chars = 0
                    for cell in row:
                        if len(cell.text) > MAX_INPUT_CHARS - input_chars:
                            raise ChunkingError("Table exceeds the chunking work limit")
                        if not cell.text.strip():
                            continue
                        label = f"R{cell.row_start + 1}C{cell.column_start + 1}"
                        entry = f"{label}: {cell.text}"
                        # Keep ordinary rows together and prefer cell boundaries in large rows.
                        if entries and len(entry) + row_chars > _WINDOW:
                            add(" | ".join(entries), index, pages, "\n")
                            entries.clear()
                            row_chars = 0
                        entries.append(entry)
                        row_chars += len(entry) + 3
                        if (
                            cell.column_header or cell.row_header or cell.row_section
                        ) and len(headers) < 16:
                            headers.append(f"{label}: {cell.text[:256]}")
                    if entries:
                        add(" | ".join(entries), index, pages, "\n")
                self._emit(group, section, " | ".join(headers), output)
                group.clear()
            elif isinstance(block, ListItem):
                marker = block.marker or ("[ordered]" if block.ordered else "•")
                indent = "  " * min(max(0, block.depth), 16)
                if block.text.strip():
                    add(f"{indent}{marker} {block.text}", index, pages, "\n")
            else:
                add(block.text, index, pages)
        self._emit(group, section, "", output)
        return tuple(output)

    def _prefix(self, section: tuple[str, ...], headers: str) -> str:
        # The full heading path stays in the chunk metadata.
        labels: list[str] = []
        budget = min(64, self._max - self._target)
        if section:
            text = "Section: " + " > ".join(h[:256] for h in section[-4:])
            labels.append(
                self._bounded_prefix(text, budget // 2 if headers else budget)
            )
        if headers:
            labels.append(
                self._bounded_prefix(
                    "Table headers: " + headers[:1024],
                    budget // 2 if section else budget,
                )
            )
        prefix = self._bounded_prefix("\n".join(filter(None, labels)), budget)
        return prefix + "\n\n" if prefix else ""

    def _bounded_prefix(self, text: str, budget: int) -> str:
        while text and self._tokenizer.count(text) > budget:
            text = text[: len(text) // 2].rstrip()
        return text

    def _fits(self, content: str, prefix: str) -> bool:
        return (
            len(content) <= _WINDOW
            and self._tokenizer.count(content) <= self._target
            and self._tokenizer.count(prefix + content, special_tokens=True)
            <= self._max
        )

    def _emit(
        self,
        group: list[_Piece],
        section: tuple[str, ...],
        headers: str,
        output: list[Chunk],
    ) -> None:
        if not group:
            return
        prefix = self._prefix(section, headers)
        pending: list[_Piece] = []
        fresh = False

        def flush() -> None:
            nonlocal pending, fresh
            content = _join(pending)
            token_count = self._tokenizer.count(content)
            if token_count < 1:
                raise ChunkingError("Source text produces no content tokens")
            if len(output) >= MAX_CHUNKS:
                raise ChunkingError("Document exceeds the chunk output limit")
            output.append(
                Chunk(
                    position=len(output),
                    content=content,
                    section_path=section,
                    section_heading=section[-1] if section else "",
                    page_references=tuple(
                        sorted({p for piece in pending for p in piece.pages})
                    ),
                    source_blocks=tuple(sorted({piece.block for piece in pending})),
                    token_count=token_count,
                    content_hash=sha256(content.encode("utf-8")).digest(),
                    embedding_input=prefix + content,
                    embedding_input_token_count=self._tokenizer.count(
                        prefix + content, special_tokens=True
                    ),
                )
            )
            pending = self._tail(pending)
            fresh = False

        for piece in group:
            start = 0
            while start < len(piece.text):
                window = piece.text[start : start + _WINDOW]
                if not window.strip():
                    start += len(window)
                    continue
                if len(piece.text) - start <= _WINDOW:
                    rest = piece.slice(start)
                    if self._fits(_join([*pending, rest]), prefix):
                        pending.append(rest)
                        fresh = True
                        break
                if fresh:
                    flush()
                    continue
                if (
                    pending
                    and len(piece.text) - start <= _WINDOW
                    and self._fits(window, prefix)
                ):
                    pending.clear()
                    continue
                end = self._split(window, pending, piece, prefix)
                if end == 0 and pending:
                    pending.clear()
                    continue
                if end == 0:
                    raise ChunkingError(
                        "Cannot fit source text in the embedding budget"
                    )
                pending.append(piece.slice(start, start + end))
                fresh = True
                start += end
                flush()
        if fresh:
            flush()

    def _split(
        self, window: str, pending: list[_Piece], piece: _Piece, prefix: str
    ) -> int:
        def fits(end: int) -> bool:
            text = window[:end]
            return bool(text.strip()) and self._fits(
                _join(
                    [*pending, _Piece(text, piece.block, piece.pages, piece.separator)]
                ),
                prefix,
            )

        # Use token ends first, then allow a character split for an oversized token.
        offsets = self._tokenizer.offsets(window)
        ends = sorted(
            {end for _, end in offsets if 0 < end <= len(window)} | {len(window)}
        )
        end = self._largest_fit(ends, fits)
        if not end:
            first = len(window) - len(window.lstrip()) + 1
            end = self._largest_fit(range(first, len(window) + 1), fits)
            if not end and fits(first):
                end = first
        if end < len(window):
            for pattern in (_STRUCTURE_BOUNDARY, _WORD_BOUNDARY):
                boundaries = list(pattern.finditer(window[:end]))
                if (
                    boundaries
                    and boundaries[-1].end() >= end * 3 // 4
                    and fits(boundaries[-1].end())
                ):
                    return boundaries[-1].end()
        return end

    @staticmethod
    def _largest_fit(ends: Sequence[int], fits: Callable[[int], bool]) -> int:
        low, high = 0, len(ends)
        best = 0
        while low < high:
            middle = (low + high) // 2
            if fits(ends[middle]):
                best = ends[middle]
                low = middle + 1
            else:
                high = middle
        return best

    def _tail(self, pieces: list[_Piece]) -> list[_Piece]:
        if not self._overlap:
            return []
        tail: list[_Piece] = []
        for piece in reversed(pieces):
            if self._tokenizer.count(_join([piece, *tail])) <= self._overlap:
                tail.insert(0, piece)
                continue
            offsets = self._tokenizer.offsets(piece.text)
            for start, _ in offsets[-self._overlap :]:
                suffix = piece.slice(start)
                if (
                    start > 0
                    and self._tokenizer.count(_join([suffix, *tail])) <= self._overlap
                ):
                    return [suffix, *tail]
            break
        return tail
