"""Stateless answer generation. Citation integrity does not prove entailment."""

import asyncio
import re
from dataclasses import dataclass
from math import isfinite
from uuid import UUID

from pydantic import ValidationError

from contextops.shared.database import AuthorizationContext
from contextops.shared.llm.exceptions import InvalidResponse, LLMError, LLMTimeout
from contextops.shared.llm.ports import LLMProviderPort
from contextops.shared.llm.schemas import LLMResponse

from .application import RetrievalAccessDenied, RetrievalDatabaseUnavailable
from .domain import HybridQuery, RetrievalMode, RetrievalWarning
from .evidence import EvidenceResult
from .hybrid import EvidenceRevalidator, RetrievalUnavailable
from .prompt import (
    ABSTENTION,
    AnswerDraft,
    AnswerStatus,
    History,
    KnowledgePrompt,
    NoEvidence,
    PromptBuilder,
)
from .search import KnowledgeSearch


class AnswerValidationFailed(Exception):
    """No valid answer after the bounded repair."""


@dataclass(frozen=True, slots=True)
class Citation:
    citation_number: int
    document_id: UUID
    document_version_id: UUID
    chunk_id: UUID
    document_name: str
    section_path: tuple[str, ...]
    page_references: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class KnowledgeAnswer:
    answer_status: AnswerStatus
    answer: str
    citations: tuple[Citation, ...]
    retrieval_mode: RetrievalMode
    warnings: tuple[RetrievalWarning, ...]


def _abstain(result: EvidenceResult) -> KnowledgeAnswer:
    return KnowledgeAnswer(
        "INSUFFICIENT_EVIDENCE", ABSTENTION, (), result.mode, result.warnings
    )


_REFERENCE = re.compile(r"\[(ev-[0-9a-f-]+)\]")


def validate_references(
    draft: AnswerDraft, available: set[str]
) -> tuple[str, tuple[str, ...]] | None:
    """Validate source membership and map model markers to first-use numbering."""
    text = draft.answer.strip()
    if draft.answer_status == "INSUFFICIENT_EVIDENCE":
        if draft.citations or text != ABSTENTION:
            return None
        return ABSTENTION, ()

    supported, marker, missing = text.partition("Missing:")
    if draft.answer_status == "PARTIAL":
        if (
            not marker
            or not any(c.isalnum() for c in missing)
            or "Missing:" in missing
            or _REFERENCE.search(missing)
        ):
            return None
    elif marker:
        return None
    plain = _REFERENCE.sub("", text)
    if any(token in plain for token in ("[", "]", "ev-")):
        return None
    claim = _REFERENCE.sub("", supported).strip()
    if claim.casefold().rstrip(".!?") == ABSTENTION.casefold().rstrip(".") or not any(
        c.isalnum() for c in claim
    ):
        return None
    ids = list(dict.fromkeys(_REFERENCE.findall(supported)))
    if not ids or set(ids) != set(draft.citations) or not set(ids).issubset(available):
        return None
    numbers = {key: i for i, key in enumerate(ids, 1)}
    return _REFERENCE.sub(lambda match: f"[{numbers[match[1]]}]", text), tuple(ids)


def _validate(
    response: LLMResponse, prompt: KnowledgePrompt, result: EvidenceResult
) -> KnowledgeAnswer | None:
    if response.tool_calls:
        return None
    draft = AnswerDraft.model_validate_json(response.text, strict=True)
    if response.structured is not None and response.structured != draft:
        return None
    sources = {item.evidence_id: item.chunk for item in prompt.evidence}
    validated = validate_references(draft, set(sources))
    if validated is None:
        return None
    answer, ids = validated
    if not ids:
        return _abstain(result)
    citations = []
    for number, key in enumerate(ids, 1):
        chunk = sources[key]
        citations.append(
            Citation(
                number,
                chunk.document_id,
                chunk.version_id,
                chunk.chunk_id,
                chunk.document_name,
                chunk.section_path,
                chunk.page_references,
            )
        )
    return KnowledgeAnswer(
        draft.answer_status, answer, tuple(citations), result.mode, result.warnings
    )


class AnswerQuestion:
    def __init__(
        self,
        search: KnowledgeSearch,
        builder: PromptBuilder,
        provider: LLMProviderPort,
        revalidator: EvidenceRevalidator,
        *,
        timeout: float = 120,
    ) -> None:
        if not isfinite(timeout) or timeout <= 0:
            raise ValueError("Invalid answer deadline")
        self._search = search
        self._builder = builder
        self._provider = provider
        self._revalidator = revalidator
        self._timeout = timeout

    async def execute(
        self,
        query: HybridQuery,
        context: AuthorizationContext,
        *,
        top_k: int = 8,
        original_question: str | None = None,
        history: History = (),
    ) -> KnowledgeAnswer:
        if not isinstance(context, AuthorizationContext):
            raise RetrievalAccessDenied("Verified caller required")
        try:
            async with asyncio.timeout(self._timeout):
                question = (
                    query.text if original_question is None else original_question
                )
                self._builder.encode_question(question)
                result = await self._search.execute(query, context, top_k=top_k)
                prompt = self._builder.build(question, result, history=history)
                if isinstance(prompt, NoEvidence):
                    return _abstain(result)
                for attempt in range(2):
                    if attempt:
                        repair = self._builder.repair(question, prompt)
                        if (
                            isinstance(repair, NoEvidence)
                            or repair.evidence != prompt.evidence
                        ):
                            break
                        prompt = repair
                    try:
                        async with asyncio.timeout(90):
                            response = await self._provider.generate(prompt.request)
                        answer = _validate(response, prompt, result)
                    except (InvalidResponse, ValidationError):
                        answer = None
                    except LLMTimeout:
                        raise LLMTimeout("Generation timed out") from None
                    except LLMError:
                        raise LLMError("Generation unavailable") from None
                    if answer is not None:
                        await self._check_current(query, context, prompt)
                        return answer
                    if not attempt:
                        await self._check_current(query, context, prompt)
                raise AnswerValidationFailed("Unable to validate generated answer")
        except TimeoutError:
            raise LLMTimeout("Answer deadline exceeded") from None

    async def _check_current(
        self, query: HybridQuery, context: AuthorizationContext, prompt: KnowledgePrompt
    ) -> None:
        ids = tuple(item.chunk.chunk_id for item in prompt.evidence)
        try:
            fresh = await self._revalidator.current(query.branch_query, context, ids)
        except RetrievalDatabaseUnavailable:
            raise RetrievalUnavailable("Evidence verification unavailable") from None
        if any(
            fresh.get(item.chunk.chunk_id) != item.chunk for item in prompt.evidence
        ):
            raise RetrievalAccessDenied("Evidence no longer available")
