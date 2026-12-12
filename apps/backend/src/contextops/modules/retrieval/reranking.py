from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class RerankPassage:
    heading: str
    content: str


class Reranker(Protocol):
    async def score(
        self, query: str, passages: tuple[RerankPassage, ...]
    ) -> tuple[float, ...]:
        """Return one relevance score per input passage, in input order."""
        ...


class RerankerUnavailable(RuntimeError):
    pass


class RerankerIntegrityError(RuntimeError):
    pass


class RerankerInputError(ValueError):
    pass


class RerankerOutputError(RuntimeError):
    pass
