import asyncio
import json
from collections.abc import AsyncIterator

import httpx
import pytest
from pydantic import BaseModel

from contextops.shared.llm.exceptions import InvalidResponse, LLMError, LLMTimeout
from contextops.shared.llm.fake import FakeProvider
from contextops.shared.llm.ollama import OllamaProvider
from contextops.shared.llm.ports import LLMProviderPort
from contextops.shared.llm.schemas import (
    Completed,
    LLMRequest,
    LLMResponse,
    Message,
    TextDelta,
    Tool,
    ToolCall,
)

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


request_data = LLMRequest(messages=(Message(role="user", content="hello"),))


class Answer(BaseModel):
    ok: bool


def frame(content: str, done: bool = True) -> dict[str, object]:
    return {
        "message": {"role": "assistant", "content": content, "thinking": "private"},
        "done": done,
        "eval_count": 2,
    }


async def test_generate() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        if req.url.path == "/api/show":
            return httpx.Response(200, json={"capabilities": ["completion", "tools"]})
        assert req.url.path == "/api/chat"
        assert (
            body["model"] == "qwen3:4b"
            and body["think"] is False
            and body["stream"] is False
        )
        assert body["messages"] == [{"role": "user", "content": "hello"}]
        assert body["format"] == Answer.model_json_schema()
        return httpx.Response(200, json=frame('{"ok":true}'))

    async with OllamaProvider(transport=httpx.MockTransport(handler)) as provider:
        await provider.check_capabilities()
        result = await provider.generate(
            LLMRequest(messages=request_data.messages, output_type=Answer)
        )
        assert result.structured == Answer(ok=True)
        assert result.usage.output_tokens == 2
        assert "private" not in repr(result)
    with pytest.raises(LLMError, match="closed"):
        await provider.generate(request_data)


class Fragments(httpx.AsyncByteStream):
    closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        last = frame("")
        last["message"] = {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "1", "function": {"name": "search", "arguments": {"q": "a"}}}
            ],
        }
        for item in [frame("hi", False), frame("!", False), last]:
            data = json.dumps(item).encode() + b"\n"
            yield data[:7]
            yield data[7:]

    async def aclose(self) -> None:
        self.closed = True


async def test_stream() -> None:
    fragments = Fragments()

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        assert body["stream"] and body["tools"][0]["function"]["name"] == "search"
        return httpx.Response(200, stream=fragments)

    async with OllamaProvider(transport=httpx.MockTransport(handler)) as provider:
        events = [
            event
            async for event in provider.stream(
                LLMRequest(
                    messages=request_data.messages,
                    tools=(
                        Tool(
                            name="search",
                            description="lookup",
                            parameters={"type": "object"},
                        ),
                    ),
                )
            )
        ]
    assert fragments.closed
    assert events[:-1] == [TextDelta(text="hi"), TextDelta(text="!")]
    final = events[-1]
    assert isinstance(final, Completed)
    assert final.response.text == "hi!"
    assert final.response.tool_calls == (
        ToolCall(name="search", arguments={"q": "a"}, id="1"),
    )


@pytest.mark.parametrize(
    "body",
    [
        "private",
        "{}",
        '{"error":"private"}',
        json.dumps(frame("partial", False)),
        json.dumps(frame("")),
    ],
)
async def test_invalid(body: str) -> None:
    async with OllamaProvider(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, text=body))
    ) as provider:
        with pytest.raises(InvalidResponse) as error:
            await provider.generate(request_data)
        assert "private" not in str(error.value)


async def test_timeout() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("private")

    async with OllamaProvider(transport=httpx.MockTransport(handler)) as provider:
        with pytest.raises(LLMTimeout, match="timed out"):
            await provider.generate(request_data)


async def test_cancel_and_limit() -> None:
    started = asyncio.Event()

    async def handler(req: httpx.Request) -> httpx.Response:
        if not started.is_set():
            started.set()
            await asyncio.Event().wait()
        return httpx.Response(200, json=frame("ok"))

    async with OllamaProvider(
        timeout=0.1, transport=httpx.MockTransport(handler)
    ) as provider:
        task = asyncio.create_task(provider.generate(request_data))
        await asyncio.wait_for(started.wait(), 1)
        with pytest.raises(LLMTimeout):
            await provider.generate(request_data)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert (await provider.generate(request_data)).text == "ok"


async def test_fake() -> None:
    result = LLMResponse(text="answer")
    fake: LLMProviderPort = FakeProvider(result)
    assert await fake.generate(request_data) == result
    assert [event async for event in fake.stream(request_data)] == [
        TextDelta(text="answer"),
        Completed(response=result),
    ]


async def test_schema_failure_and_http_failure() -> None:
    responses = iter(
        [
            httpx.Response(200, json=frame('{"ok":"private"}')),
            httpx.Response(500, text="private"),
        ]
    )
    async with OllamaProvider(
        transport=httpx.MockTransport(lambda req: next(responses))
    ) as provider:
        with pytest.raises(InvalidResponse) as invalid:
            await provider.generate(
                LLMRequest(messages=request_data.messages, output_type=Answer)
            )
        with pytest.raises(LLMError) as unavailable:
            await provider.generate(request_data)
        assert "private" not in str(invalid.value) + str(unavailable.value)


async def test_interrupted_stream() -> None:
    fragments = Fragments()
    responses = iter(
        [
            httpx.Response(200, stream=fragments),
            httpx.Response(200, json=frame("partial", False)),
        ]
    )
    async with OllamaProvider(
        transport=httpx.MockTransport(lambda req: next(responses))
    ) as provider:
        stream = provider.stream(request_data)
        await anext(stream)
        await stream.aclose()
        assert fragments.closed
        with pytest.raises(InvalidResponse):
            async for event in provider.stream(request_data):
                assert isinstance(event, TextDelta)


async def test_reject_remote() -> None:
    with pytest.raises(ValueError):
        OllamaProvider(base_url="https://example.com")
    async with OllamaProvider(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={
                    "capabilities": ["completion", "tools"],
                    "remote_host": "private",
                },
            )
        )
    ) as provider:
        with pytest.raises(LLMError):
            await provider.check_capabilities()
