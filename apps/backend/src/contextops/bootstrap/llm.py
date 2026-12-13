import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Literal

from httpx import InvalidURL

from contextops.shared.config import ServiceSettings
from contextops.shared.llm.exceptions import InvalidResponse, LLMError
from contextops.shared.llm.ollama import OllamaProvider
from contextops.shared.llm.ports import LLMProviderPort
from contextops.shared.llm.schemas import LLMRequest, LLMResponse, LLMStreamEvent


class LLMSettings(ServiceSettings):
    llm_provider: Literal["ollama"] = "ollama"
    llm_model: str = "qwen3:4b"
    ollama_base_url: str = "http://localhost:11434"
    llm_concurrency: int = 1
    llm_timeout_seconds: float = 120


@asynccontextmanager
async def open_llm(settings: LLMSettings) -> AsyncIterator[LLMProviderPort]:
    async with OllamaProvider(
        model=settings.llm_model,
        base_url=settings.ollama_base_url,
        concurrency=settings.llm_concurrency,
        timeout=settings.llm_timeout_seconds,
    ) as provider:
        await provider.check_capabilities()
        yield provider


class LazyLLM:
    """Share a checked provider per lifespan. Retry failed initialization on the next ask."""

    def __init__(self, resources: AsyncExitStack) -> None:
        self._resources = resources
        self._lock = asyncio.Lock()
        self._provider: LLMProviderPort | None = None

    async def _get(self) -> LLMProviderPort:
        async with self._lock:
            if self._provider is None:
                try:
                    self._provider = await self._resources.enter_async_context(
                        open_llm(LLMSettings())
                    )
                except (ValueError, InvalidResponse, InvalidURL):
                    raise LLMError("Local inference initialization failed") from None
            return self._provider

    async def generate(self, request: LLMRequest) -> LLMResponse:
        return await (await self._get()).generate(request)

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMStreamEvent]:
        provider = await self._get()
        async for event in provider.stream(request):
            yield event
