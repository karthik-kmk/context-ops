import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from contextops.modules.identity.auth import AuthContext, AuthError
from contextops.modules.identity.auth_api import (
    AuthHttp,
    AuthRoute,
    Http,
    Problem,
    auth_profile,
    problem,
    require_auth,
    require_csrf_header,
)
from contextops.modules.identity.auth_security import ValkeyUserLimiter
from contextops.shared.database import AuthorizationContext
from contextops.shared.embedding import EmbeddingError, EmbeddingErrorCode

from .application import RetrievalAccessDenied
from .domain import (
    HybridQuery,
    InvalidQuery,
    RetrievalMode,
    RetrievalWarning,
    Visibility,
)
from .hybrid import RetrievalUnavailable
from .reranking import RerankerInputError
from .search import KnowledgeSearch

SEARCH_DEADLINE_SECONDS = 120.0


class SearchFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    visibility: Visibility | None = None
    document_ids: tuple[UUID, ...] = Field(default=(), max_length=50)


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(default=5, ge=1, le=20, strict=True)
    filters: SearchFilters = Field(default_factory=SearchFilters)


class SearchScores(BaseModel):
    vector_similarity: float | None = None
    keyword_score: float | None = None
    rrf_score: float | None = None
    reranker_score: float | None = None


class SearchHit(BaseModel):
    chunk_id: UUID
    document_id: UUID
    document_version_id: UUID
    document_name: str
    section_path: tuple[str, ...]
    page_references: tuple[int, ...]
    content: str
    rank: int
    scores: SearchScores


class SearchResponse(BaseModel):
    query: str
    results: list[SearchHit]
    retrieval_mode: RetrievalMode
    reranked: bool
    warnings: tuple[RetrievalWarning, ...]


def retrieval_unavailable() -> AuthError:
    return AuthError(
        503, "RETRIEVAL_UNAVAILABLE", "Knowledge retrieval is temporarily unavailable."
    )


def _invalid() -> AuthError:
    return AuthError(
        422, "VALIDATION_ERROR", "The search query or filters are invalid."
    )


class SearchRoute(AuthRoute):
    timeout_code = "RETRIEVAL_TIMEOUT"
    timeout_detail = "Knowledge retrieval timed out."

    def get_route_handler(
        self,
    ) -> Callable[[Request], Coroutine[object, object, Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                async with asyncio.timeout(SEARCH_DEADLINE_SECONDS):
                    return await handler(request)
            except TimeoutError:
                return problem(AuthError(504, self.timeout_code, self.timeout_detail))

        return handle


@dataclass(frozen=True, slots=True)
class SearchHttp:
    service: KnowledgeSearch
    limiter: ValkeyUserLimiter


def search_http(request: Request) -> SearchHttp:
    runtime: SearchHttp | None = request.state.search_http
    if runtime is None:
        raise retrieval_unavailable()
    return runtime


router = APIRouter(
    prefix="/api/v1/knowledge", tags=["knowledge"], route_class=SearchRoute
)
SEARCH_PROBLEM_RESPONSES: dict[int | str, dict[str, Any]] = {
    status: {
        "content": {"application/problem+json": {"schema": Problem.model_json_schema()}}
    }
    for status in (401, 403, 422, 429, 500, 503, 504)
}


@router.post("/search", responses=SEARCH_PROBLEM_RESPONSES)
async def search(
    request: Request,
    body: SearchRequest,
    actor: Annotated[AuthContext, Depends(require_auth)],
    _csrf: Annotated[None, Depends(require_csrf_header)],
    http: Annotated[SearchHttp, Depends(search_http)],
    auth: Http,
) -> SearchResponse:
    try:
        query = HybridQuery(
            body.query, body.filters.visibility, body.filters.document_ids
        )
        await http.limiter.check(actor.tenant_id, actor.user_id)
        result = await http.service.execute(
            query,
            AuthorizationContext(actor.tenant_id, actor.user_id),
            top_k=body.top_k,
        )
    except (InvalidQuery, RerankerInputError):
        raise _invalid() from None
    except EmbeddingError as error:
        if error.code in (
            EmbeddingErrorCode.INVALID_INPUT,
            EmbeddingErrorCode.INPUT_TOO_LARGE,
        ):
            raise _invalid() from None
        raise
    except RetrievalAccessDenied:
        raise AuthError(
            403, "FORBIDDEN", "Knowledge retrieval is not authorized."
        ) from None
    except RetrievalUnavailable:
        raise retrieval_unavailable() from None

    await recheck_session(request, auth, actor)
    hits = []
    for rank, item in enumerate(result.items, 1):
        chunk, signals = item.chunk, item.ranking
        hits.append(
            SearchHit(
                chunk_id=chunk.chunk_id,
                document_id=chunk.document_id,
                document_version_id=chunk.version_id,
                document_name=chunk.document_name,
                section_path=chunk.section_path,
                page_references=chunk.page_references,
                content=chunk.content,
                rank=rank,
                scores=SearchScores(
                    vector_similarity=signals.vector.cosine_similarity
                    if signals and signals.vector
                    else None,
                    keyword_score=signals.keyword.keyword_score
                    if signals and signals.keyword
                    else None,
                    rrf_score=signals.rrf_score if signals else None,
                    reranker_score=signals.reranker_score if signals else None,
                ),
            )
        )
    return SearchResponse(
        query=body.query,
        results=hits,
        retrieval_mode=result.mode,
        reranked=result.reranked,
        warnings=result.warnings,
    )


async def recheck_session(request: Request, auth: AuthHttp, actor: AuthContext) -> None:
    current = (await auth_profile(request, auth)).context
    current.require_password_changed()
    if (current.tenant_id, current.user_id, current.session_id) != (
        actor.tenant_id,
        actor.user_id,
        actor.session_id,
    ):
        raise AuthError(403, "FORBIDDEN", "Knowledge retrieval is not authorized.")
