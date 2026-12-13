from collections.abc import AsyncIterator

from .schemas import Completed, LLMRequest, LLMResponse, LLMStreamEvent, TextDelta


class FakeProvider:
    def __init__(self, response: LLMResponse):
        self.response = response

    async def generate(self, request: LLMRequest) -> LLMResponse:
        return self.response

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMStreamEvent]:
        if self.response.text:
            yield TextDelta(text=self.response.text)
        yield Completed(response=self.response)
