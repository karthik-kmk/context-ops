"""Opt in only after the operator provisions the pinned local manifest."""

import asyncio
import os
from uuid import UUID

import httpx
import pytest
from answer_probe import MODEL, verify_model

from contextops.modules.retrieval.domain import ChunkEvidence, RetrievalMode
from contextops.modules.retrieval.evidence import (
    EvidenceItem,
    EvidenceKind,
    EvidenceResult,
    serialize_evidence,
)
from contextops.modules.retrieval.prompt import (
    KnowledgePrompt,
    NoEvidence,
    PromptBuilder,
    QuestionTooLong,
)
from contextops.shared.llm.ollama import OllamaProvider, _payload
from contextops.shared.llm.schemas import Completed, LLMRequest, Message, TextDelta


def fixture(length):
    key = UUID(int=1)
    chunk = ChunkEvidence(
        key,
        UUID(int=2),
        UUID(int=3),
        "Fixture",
        "a" * length,
        "Heading",
        ("Heading",),
        (1,),
        1,
    )
    item = EvidenceItem(chunk, EvidenceKind.ANCHOR, key)
    return EvidenceResult((item,), "", 0, RetrievalMode.HYBRID, (), False)


def boundary():
    size = 4000 - len(serialize_evidence(fixture(0).items).encode())
    builder = PromptBuilder()
    question = "What is known?".ljust(256, "x")
    with pytest.raises(QuestionTooLong):
        builder.build(question + "?", fixture(size))
    assert isinstance(builder.build(question, fixture(size + 1)), NoEvidence)
    result = builder.build(question, fixture(size))
    assert isinstance(result, KnowledgePrompt)
    return result


def test_conservative_boundary():
    assert boundary().estimated_input_tokens + 1000 + 1000 <= 8192


@pytest.mark.skipif(
    os.getenv("CONTEXTOPS_REAL_OLLAMA") != "1",
    reason="requires operator-provisioned local Qwen",
)
def test_real_model():
    prompt = boundary()
    with httpx.Client(
        base_url="http://127.0.0.1:11434", timeout=90, trust_env=False
    ) as client:
        print("initially_loaded", verify_model(client))
        payload = _payload(prompt.request, MODEL, False)
        measured = client.post("/api/chat", json=payload).raise_for_status().json()
        assert not measured["message"].get("thinking")
        actual = measured["prompt_eval_count"]
        print(
            "estimated",
            prompt.estimated_input_tokens,
            "actual",
            actual,
            "generated",
            measured["eval_count"],
        )
        assert 0 < actual <= prompt.estimated_input_tokens and actual + 1000 <= 8192
        payload["messages"] = [{"role": "user", "content": " x" * 10000}]
        payload["options"]["num_predict"] = 1
        rejected = client.post("/api/chat", json=payload)
        assert (
            rejected.status_code == 400
            and "context" in rejected.json()["error"].lower()
        )

    async def exercise():
        async with OllamaProvider(timeout=90) as provider:
            await provider.check_capabilities()
            answer = await provider.generate(prompt.request)
            assert answer.structured is not None
            request = LLMRequest(
                messages=(Message(role="user", content="Say hello"),),
                context_window=8192,
                max_tokens=1000,
            )
            events = [e async for e in provider.stream(request)]
            assert isinstance(events[-1], Completed)
            text = "".join(e.text for e in events if isinstance(e, TextDelta))
            assert text and text == events[-1].response.text and "<think>" not in text
            print("stream", events[-1].response.usage)

    asyncio.run(exercise())
