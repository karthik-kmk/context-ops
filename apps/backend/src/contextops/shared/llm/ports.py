from collections.abc import AsyncIterator
from typing import Protocol

from .schemas import LLMRequest, LLMResponse, LLMStreamEvent


class LLMProviderPort(Protocol):
    async def generate(self, request: LLMRequest) -> LLMResponse: ...
    def stream(self, request: LLMRequest) -> AsyncIterator[LLMStreamEvent]: ...
