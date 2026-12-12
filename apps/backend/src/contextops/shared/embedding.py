from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

type EmbeddingVector = tuple[float, ...]


@dataclass(frozen=True, slots=True)
class EmbeddingModel:
    name: str
    revision: str
    dimensions: int
    max_input_tokens: int
    input_format: str


class EmbeddingErrorCode(StrEnum):
    INVALID_INPUT = "EMBEDDING_INVALID_INPUT"
    INPUT_TOO_LARGE = "EMBEDDING_INPUT_TOO_LARGE"
    MODEL_UNAVAILABLE = "EMBEDDING_MODEL_UNAVAILABLE"
    MODEL_INTEGRITY_FAILED = "EMBEDDING_MODEL_INTEGRITY_FAILED"
    INFERENCE_FAILED = "EMBEDDING_FAILED"
    INVALID_OUTPUT = "EMBEDDING_INVALID_OUTPUT"


class EmbeddingError(RuntimeError):
    def __init__(self, code: EmbeddingErrorCode) -> None:
        self.code = code
        super().__init__(code.value)


class EmbeddingPort(Protocol):
    @property
    def identity(self) -> EmbeddingModel: ...

    async def embed_documents(
        self, inputs: Sequence[str]
    ) -> tuple[EmbeddingVector, ...]:
        """Embed exact document strings in input order. An empty batch returns empty."""
        ...

    async def embed_query(self, query: str) -> EmbeddingVector:
        """Embed a nonblank query with the provider's retrieval formatting."""
        ...
