import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing, asynccontextmanager
from typing import Literal, Self

import httpx
from pydantic import BaseModel, Field, NonNegativeInt

from .exceptions import InvalidResponse, LLMError, LLMTimeout
from .schemas import (
    Completed,
    LLMRequest,
    LLMResponse,
    LLMStreamEvent,
    TextDelta,
    ToolCall,
    Usage,
)


class _Call(BaseModel):
    id: str | None = None
    function: ToolCall


class _Message(BaseModel):
    role: Literal["assistant"]
    content: str
    tool_calls: list[_Call] = Field(default_factory=list)


class _Frame(BaseModel):
    message: _Message
    done: bool
    done_reason: Literal["stop"] | None = None
    prompt_eval_count: NonNegativeInt | None = None
    eval_count: NonNegativeInt | None = None
    error: None = None


def _payload(request: LLMRequest, model: str, stream: bool) -> dict[str, object]:
    messages = []
    for message in request.messages:
        item = message.model_dump(exclude_none=True, exclude={"tool_calls"})
        if message.tool_calls:
            item["tool_calls"] = [
                {
                    "function": call.model_dump(exclude={"id"}),
                    **({"id": call.id} if call.id else {}),
                }
                for call in message.tool_calls
            ]
        messages.append(item)
    options: dict[str, int | float] = {
        "temperature": request.temperature,
        "num_predict": request.max_tokens,
    }
    if request.context_window is not None:
        options["num_ctx"] = request.context_window
    body: dict[str, object] = dict(
        model=model,
        messages=messages,
        stream=stream,
        think=False,
        options=options,
    )
    if request.context_window is not None:
        body.update(truncate=False, shift=False)
    if request.tools:
        body["tools"] = [
            {"type": "function", "function": tool.model_dump()}
            for tool in request.tools
        ]
    if request.output_type:
        body["format"] = request.output_type.model_json_schema()
    return body


class OllamaProvider:
    def __init__(
        self,
        *,
        model: str = "qwen3:4b",
        base_url: str = "http://localhost:11434",
        concurrency: int = 1,
        timeout: float = 120,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        url = httpx.URL(base_url)
        if (
            url.scheme not in ("http", "https")
            or url.host not in ("localhost", "127.0.0.1", "::1", "host.docker.internal")
            or url.userinfo
            or url.query
            or url.fragment
            or url.path != "/"
        ):
            raise ValueError("Expected a local Ollama origin")
        if (
            concurrency < 1
            or timeout <= 0
            or not model.strip()
            or "cloud" in model.lower()
        ):
            raise ValueError("Invalid local inference configuration")
        self._model = model
        self._slots = asyncio.Semaphore(concurrency)
        self._timeout = timeout
        self._client = httpx.AsyncClient(
            base_url=url, timeout=timeout, transport=transport, trust_env=False
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()

    @asynccontextmanager
    async def _guard(self) -> AsyncIterator[None]:
        try:
            await asyncio.wait_for(self._slots.acquire(), self._timeout)
            try:
                if self._client.is_closed:
                    raise LLMError("Provider closed")
                yield
            finally:
                self._slots.release()
        except (TimeoutError, httpx.TimeoutException):
            raise LLMTimeout("Inference timed out") from None
        except httpx.HTTPError:
            raise LLMError("Local inference unavailable") from None
        except (ValueError, RecursionError):
            raise InvalidResponse("Invalid model response") from None

    async def check_capabilities(self) -> None:
        async with self._guard():
            result = await self._client.post("/api/show", json={"model": self._model})
            data = result.raise_for_status().json()
            caps = data.get("capabilities") if isinstance(data, dict) else None
            if (
                not isinstance(caps, list)
                or "completion" not in caps
                or "tools" not in caps
                or data.get("remote_host")
            ):
                raise LLMError("Local model capabilities unavailable")

    async def generate(self, request: LLMRequest) -> LLMResponse:
        async with aclosing(self._events(request, False)) as events:
            async for event in events:
                if isinstance(event, Completed):
                    return event.response
        raise InvalidResponse("Missing completion")

    def stream(self, request: LLMRequest) -> AsyncGenerator[LLMStreamEvent]:
        return self._events(request, True)

    async def _events(
        self, request: LLMRequest, stream: bool
    ) -> AsyncGenerator[LLMStreamEvent]:
        parts: list[str] = []
        calls: list[ToolCall] = []
        async with self._guard():
            async with self._client.stream(
                "POST", "/api/chat", json=_payload(request, self._model, stream)
            ) as response:
                response.raise_for_status()
                async for raw in _records(response, stream):
                    frame = _Frame.model_validate_json(raw, strict=True)
                    message = frame.message
                    calls.extend(
                        call.function.model_copy(update={"id": call.id})
                        for call in message.tool_calls
                    )
                    if message.content:
                        parts.append(message.content)
                        if stream:
                            yield TextDelta(text=message.content)
                    if frame.done:
                        break
                else:
                    raise InvalidResponse("Incomplete inference")
            text = "".join(parts)
            if not text.strip() and not calls:
                raise InvalidResponse("Empty inference")
            structured = (
                request.output_type.model_validate_json(text, strict=True)
                if request.output_type and not calls
                else None
            )
            final = LLMResponse(
                text=text,
                structured=structured,
                tool_calls=tuple(calls),
                usage=Usage(
                    input_tokens=frame.prompt_eval_count, output_tokens=frame.eval_count
                ),
            )
        yield Completed(response=final)


async def _records(
    response: httpx.Response, stream: bool
) -> AsyncIterator[str | bytes]:
    if stream:
        async for line in response.aiter_lines():
            if line.strip():
                yield line
    else:
        yield await response.aread()
