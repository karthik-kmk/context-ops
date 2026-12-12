from importlib import import_module
from pathlib import Path
from typing import Protocol, cast

from .chunking import ChunkingError

BGE_TOKENIZER_REVISION = "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a"


class _Encoding(Protocol):
    @property
    def ids(self) -> list[int]: ...

    @property
    def offsets(self) -> list[tuple[int, int]]: ...


class _Tokenizer(Protocol):
    def encode(self, sequence: str, *, add_special_tokens: bool) -> _Encoding: ...


class BgeTokenizer:
    """Read a provisioned BGE tokenizer without loading an embedding model."""

    def __init__(self, tokenizer_file: Path) -> None:
        if not tokenizer_file.is_file():
            raise ChunkingError("BGE tokenizer artifact is unavailable")
        try:
            tokenizer = import_module("tokenizers").Tokenizer.from_file(
                str(tokenizer_file)
            )
            tokenizer.no_truncation()
            tokenizer.no_padding()
        except Exception:
            raise ChunkingError("Cannot initialize the local BGE tokenizer") from None
        self._tokenizer = cast(_Tokenizer, tokenizer)

    def count(self, text: str, *, special_tokens: bool = False) -> int:
        return len(self._tokenizer.encode(text, add_special_tokens=special_tokens).ids)

    def encode(self, text: str) -> tuple[int, ...]:
        return tuple(self._tokenizer.encode(text, add_special_tokens=True).ids)

    def offsets(self, text: str) -> tuple[tuple[int, int], ...]:
        return tuple(self._tokenizer.encode(text, add_special_tokens=False).offsets)
