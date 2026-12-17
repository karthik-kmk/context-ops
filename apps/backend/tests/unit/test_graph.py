import asyncio
import time
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from contextops.modules.agent.graph import _invoke
from contextops.modules.agent.orchestration import AgentState
from contextops.shared.llm.fake import FakeProvider
from contextops.shared.llm.schemas import LLMRequest, LLMResponse

abstention = '{"answer_status":"INSUFFICIENT_EVIDENCE","answer":"Insufficient evidence.","citations":[]}'


def test_foundation() -> None:
    asyncio.run(verify())


async def verify() -> None:
    state = AgentState(execution=uuid4(), conversation=uuid4(), question="question")
    saver = InMemorySaver()
    provider = FakeProvider(LLMResponse(text=abstention))
    end = time.time() + 10
    paused = await _invoke(state, provider, saver, end, pause=True)
    assert paused.iterations == 1 and paused.final is None
    done = await _invoke(state, provider, saver, end)
    assert (
        done.final
        and done.final.answer == "Insufficient evidence."
        and done.iterations == 2
    )
    with pytest.raises(PermissionError):
        await _invoke(
            state.model_copy(update={"conversation": uuid4()}), provider, saver, end
        )
    limited = state.model_copy(
        update={"iterations": 6, "reads": 9, "proposal_id": uuid4()}
    )
    assert (await _invoke(limited, provider, InMemorySaver(), end)).error == "limit"
    assert state.can_read(3) and not state.can_read(4)
    assert not limited.can_read(2) and not limited.can_propose()
    assert (await _invoke(state, provider, InMemorySaver(), 0)).error == "deadline"

    class Slow(FakeProvider):
        async def generate(self, request: LLMRequest) -> LLMResponse:
            await asyncio.sleep(5)
            return self.response

    assert (
        await _invoke(
            state, Slow(provider.response), InMemorySaver(), time.time() + 0.1
        )
    ).error == "deadline"
