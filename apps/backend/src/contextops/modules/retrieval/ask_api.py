from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from contextops.modules.identity.auth import AuthContext, AuthError
from contextops.modules.identity.auth_api import (
    Http,
    Problem,
    require_auth,
    require_csrf_header,
)
from contextops.modules.identity.auth_security import ValkeyUserLimiter
from contextops.shared.database import AuthorizationContext
from contextops.shared.embedding import EmbeddingError, EmbeddingErrorCode
from contextops.shared.llm.exceptions import LLMError, LLMTimeout

from .answer import AnswerQuestion, AnswerValidationFailed, KnowledgeAnswer
from .application import RetrievalAccessDenied
from .domain import HybridQuery, InvalidQuery
from .hybrid import RetrievalUnavailable
from .prompt import QuestionTooLong
from .reranking import RerankerInputError
from .search_api import (
    SEARCH_PROBLEM_RESPONSES,
    SearchFilters,
    SearchRoute,
    recheck_session,
    retrieval_unavailable,
)


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=2000)
    filters: SearchFilters = Field(default_factory=SearchFilters)


class AskRoute(SearchRoute):
    timeout_code = "LLM_TIMEOUT"
    timeout_detail = "Knowledge answer timed out."


@dataclass(frozen=True, slots=True)
class AskHttp:
    service: AnswerQuestion
    general: ValkeyUserLimiter
    limiter: ValkeyUserLimiter


def ask_http(request: Request) -> AskHttp:
    runtime: AskHttp | None = request.state.ask_http
    if runtime is None:
        raise retrieval_unavailable()
    return runtime


router = APIRouter(prefix="/api/v1/knowledge", tags=["knowledge"], route_class=AskRoute)


@router.post(
    "/ask",
    responses={
        **SEARCH_PROBLEM_RESPONSES,
        502: {
            "content": {
                "application/problem+json": {"schema": Problem.model_json_schema()}
            }
        },
    },
)
async def ask(
    request: Request,
    body: AskRequest,
    actor: Annotated[AuthContext, Depends(require_auth)],
    _csrf: Annotated[None, Depends(require_csrf_header)],
    http: Annotated[AskHttp, Depends(ask_http)],
    auth: Http,
) -> KnowledgeAnswer:
    await http.general.check(actor.tenant_id, actor.user_id)
    await http.limiter.check(actor.tenant_id, actor.user_id)
    try:
        query = HybridQuery(
            body.question, body.filters.visibility, body.filters.document_ids
        )
        result = await http.service.execute(
            query, AuthorizationContext(actor.tenant_id, actor.user_id)
        )
    except (InvalidQuery, QuestionTooLong, RerankerInputError):
        raise AuthError(
            422, "VALIDATION_ERROR", "Invalid question or filters."
        ) from None
    except EmbeddingError as error:
        if error.code in (
            EmbeddingErrorCode.INVALID_INPUT,
            EmbeddingErrorCode.INPUT_TOO_LARGE,
        ):
            raise AuthError(
                422, "VALIDATION_ERROR", "Invalid question or filters."
            ) from None
        raise retrieval_unavailable() from None
    except RetrievalAccessDenied:
        raise AuthError(
            403, "FORBIDDEN", "Knowledge retrieval is not authorized."
        ) from None
    except RetrievalUnavailable:
        raise retrieval_unavailable() from None
    except AnswerValidationFailed:
        raise AuthError(
            502, "ANSWER_VALIDATION_FAILED", "Unable to validate the generated answer."
        ) from None
    except LLMTimeout:
        raise AuthError(504, AskRoute.timeout_code, AskRoute.timeout_detail) from None
    except LLMError:
        raise AuthError(
            503, "LLM_UNAVAILABLE", "Answer generation is temporarily unavailable."
        ) from None
    await recheck_session(request, auth, actor)
    return result
