from dataclasses import dataclass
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
class EvidenceMetadata:
    chunk_id: UUID
    document_id: UUID
    version_id: UUID
    document_name: str
    content: str
    section_heading: str
    section_path: tuple[str, ...]
    page_references: tuple[int, ...]
    position: int
    rank: int


@dataclass(frozen=True, slots=True)
class VectorQuery(RetrievalQuery):
    pass


@dataclass(frozen=True, slots=True)
class KeywordQuery(RetrievalQuery):
    pass


@dataclass(frozen=True, slots=True)
class EvidenceCandidate(EvidenceMetadata):
    cosine_similarity: float


@dataclass(frozen=True, slots=True)
class KeywordCandidate(EvidenceMetadata):
    keyword_score: float
