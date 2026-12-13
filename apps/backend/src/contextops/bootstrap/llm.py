from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal

from contextops.shared.config import ServiceSettings
from contextops.shared.llm.ollama import OllamaProvider
from contextops.shared.llm.ports import LLMProviderPort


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
