from dataclasses import dataclass, field
from enum import StrEnum
from uuid import UUID

from contextops.modules.documents.domain import Visibility as Visibility

DEFAULT_CANDIDATE_LIMIT = 20
MAX_CANDIDATE_LIMIT = 20
MAX_DOCUMENT_FILTERS = 50
MAX_QUERY_LENGTH = 2000


class InvalidQuery(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class RetrievalQuery:
    text: str
    visibility: Visibility | None = None
    document_ids: tuple[UUID, ...] = ()
    limit: int = DEFAULT_CANDIDATE_LIMIT

    def __post_init__(self) -> None:
        if (
            not isinstance(self.text, str)
            or not 1 <= len(self.text) <= MAX_QUERY_LENGTH
            or not self.text.strip()
        ):
            raise InvalidQuery(
                "Query must contain 1 to 2000 characters and be nonblank"
            )
        if self.visibility is not None and not isinstance(self.visibility, Visibility):
            raise InvalidQuery("Invalid visibility filter")
        if (
            not isinstance(self.document_ids, tuple)
            or len(self.document_ids) > MAX_DOCUMENT_FILTERS
            or any(not isinstance(value, UUID) for value in self.document_ids)
        ):
            raise InvalidQuery("Document filter must contain at most 50 document IDs")
        if type(self.limit) is not int or not 1 <= self.limit <= MAX_CANDIDATE_LIMIT:
            raise InvalidQuery("Candidate limit must be between 1 and 20")


@dataclass(frozen=True, slots=True)
class SourceSpan:
    """Exact offsets in a single coordinate space for an immutable source version."""

    start: int
    end: int

    def __post_init__(self) -> None:
        if (
            type(self.start) is not int
            or type(self.end) is not int
            or not 0 <= self.start < self.end
        ):
            raise ValueError("Invalid evidence source span")


@dataclass(frozen=True, slots=True)
class ChunkEvidence:
    chunk_id: UUID
    document_id: UUID
    version_id: UUID
    document_name: str
    content: str
    section_heading: str
    section_path: tuple[str, ...]
    page_references: tuple[int, ...]
    position: int
    source_span: SourceSpan | None = field(default=None, kw_only=True)


@dataclass(frozen=True, slots=True)
class EvidenceMetadata(ChunkEvidence):
    rank: int


@dataclass(frozen=True, slots=True)
class VectorQuery(RetrievalQuery):
    pass


@dataclass(frozen=True, slots=True)
class KeywordQuery(RetrievalQuery):
    pass


@dataclass(frozen=True, slots=True)
class HybridQuery:
    text: str
    visibility: Visibility | None = None
    document_ids: tuple[UUID, ...] = ()
    limit: int = DEFAULT_CANDIDATE_LIMIT
    branch_query: RetrievalQuery = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if type(self.limit) is not int or not 1 <= self.limit <= MAX_CANDIDATE_LIMIT:
            raise InvalidQuery("Candidate limit must be between 1 and 20")
        object.__setattr__(
            self,
            "branch_query",
            RetrievalQuery(self.text, self.visibility, self.document_ids),
        )


@dataclass(frozen=True, slots=True)
class EvidenceCandidate(EvidenceMetadata):
    cosine_similarity: float


@dataclass(frozen=True, slots=True)
class KeywordCandidate(EvidenceMetadata):
    keyword_score: float


class RetrievalMode(StrEnum):
    HYBRID = "HYBRID"
    VECTOR_ONLY = "VECTOR_ONLY"
    KEYWORD_ONLY = "KEYWORD_ONLY"


class RetrievalWarning(StrEnum):
    VECTOR_UNAVAILABLE = "VECTOR_UNAVAILABLE"
    KEYWORD_UNAVAILABLE = "KEYWORD_UNAVAILABLE"
    RERANKER_UNAVAILABLE = "RERANKER_UNAVAILABLE"
    RERANKER_TIMEOUT = "RERANKER_TIMEOUT"


@dataclass(frozen=True, slots=True)
class VectorRank:
    rank: int
    cosine_similarity: float


@dataclass(frozen=True, slots=True)
class KeywordRank:
    rank: int
    keyword_score: float


@dataclass(frozen=True, slots=True)
class HybridCandidate:
    evidence: ChunkEvidence
    rank: int
    rrf_score: float
    vector: VectorRank | None
    keyword: KeywordRank | None
    rrf_rank: int = 0
    reranker_score: float | None = None


@dataclass(frozen=True, slots=True)
class HybridResult:
    candidates: tuple[HybridCandidate, ...]
    mode: RetrievalMode
    warnings: tuple[RetrievalWarning, ...]
    reranked: bool = False
