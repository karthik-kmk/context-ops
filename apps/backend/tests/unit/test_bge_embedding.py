import asyncio
import os
from math import hypot, isclose
from pathlib import Path
from threading import Event
from time import perf_counter

import pytest

from contextops.modules.documents.bge_embedding import (
    BGE_MODEL,
    QUERY_INSTRUCTION,
    BgeEmbedding,
    _load_backend,
)
from contextops.modules.documents.bge_tokenizer import BgeTokenizer
from contextops.modules.documents.chunking import DocumentChunker
from contextops.modules.documents.parsed_document import (
    BlockContext,
    Paragraph,
    ParsedDocument,
)
from contextops.shared.embedding import EmbeddingError, EmbeddingErrorCode


class FakeBackend:
    def __init__(self):
        self.texts = []
        self.batches = []

    def encode(self, text):
        self.texts.append(text)
        return (101, len(self.texts), *((5,) * (len(text.split()) - 1)), 102)

    def infer(self, batch):
        self.batches.append(batch)
        return [[2.0 if i == ids[1] else 0.0 for i in range(384)] for ids in batch]


def test_lazy_loading_order_batching_and_query_instruction():
    backend = FakeBackend()
    loads = []

    def load(path, threads):
        loads.append((path, threads))
        return backend

    async def exercise():
        directory = Path("models")
        adapter = BgeEmbedding(directory, batch_size=2, loader=load)
        assert adapter.identity == BGE_MODEL
        assert await adapter.embed_documents(()) == ()
        assert loads == []
        strings = ("Section: Stock\n\nCount boxes.", "  Exact input  ", "Inventory.")
        vectors = await adapter.embed_documents(strings)
        query = await adapter.embed_query("Where is the stock?")
        assert loads == [(directory, 2)]
        assert backend.texts == [*strings, QUERY_INSTRUCTION + "Where is the stock?"]
        assert [len(batch) for batch in backend.batches] == [2, 1, 1]
        assert [vector.index(1.0) for vector in (*vectors, query)] == [1, 2, 3, 4]

    asyncio.run(exercise())


@pytest.mark.parametrize("value", ["", "\n ", 1])
def test_invalid_inputs_do_not_load_model(value):
    def unexpected(*_):
        pytest.fail("Invalid input must not load the backend")

    async def exercise():
        adapter = BgeEmbedding(Path("models"), loader=unexpected)
        for request in (adapter.embed_documents([value]), adapter.embed_query(value)):
            with pytest.raises(EmbeddingError) as failure:
                await request
            assert failure.value.code == EmbeddingErrorCode.INVALID_INPUT

    asyncio.run(exercise())


def test_exact_boundaries_include_special_tokens_and_query_prefix():
    backend = FakeBackend()

    async def exercise():
        adapter = BgeEmbedding(Path("models"), loader=lambda *_: backend)
        assert len(await adapter.embed_documents(["word " * 510])) == 1
        prefix_words = len(QUERY_INSTRUCTION.split())
        assert len(await adapter.embed_query("word " * (510 - prefix_words))) == 384
        for request in (
            adapter.embed_documents(["valid", "word " * 511]),
            adapter.embed_query("word " * (511 - prefix_words)),
        ):
            with pytest.raises(EmbeddingError) as failure:
                await request
            assert failure.value.code == EmbeddingErrorCode.INPUT_TOO_LARGE
        assert [len(batch[0]) for batch in backend.batches] == [512, 512]

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "result",
    [[], [[1.0]], [[0.0] * 384], [[float("nan")] * 384], [[float("inf")] * 384]],
)
def test_invalid_outputs(result):
    class InvalidBackend(FakeBackend):
        def infer(self, batch):
            return result

    adapter = BgeEmbedding(Path("models"), loader=lambda *_: InvalidBackend())
    with pytest.raises(EmbeddingError) as failure:
        asyncio.run(adapter.embed_query("fixture"))
    assert failure.value.code == EmbeddingErrorCode.INVALID_OUTPUT


def test_missing_corrupt_and_failing_backends_return_typed_errors(tmp_path):
    def corrupt(*_):
        raise ValueError("arbitrary private path")

    class FailedBackend(FakeBackend):
        def infer(self, batch):
            raise RuntimeError("arbitrary private input")

    for adapter, code in (
        (BgeEmbedding(tmp_path), EmbeddingErrorCode.MODEL_UNAVAILABLE),
        (BgeEmbedding(tmp_path, loader=corrupt), EmbeddingErrorCode.MODEL_UNAVAILABLE),
        (
            BgeEmbedding(tmp_path, loader=lambda *_: FailedBackend()),
            EmbeddingErrorCode.INFERENCE_FAILED,
        ),
    ):
        with pytest.raises(EmbeddingError) as failure:
            asyncio.run(adapter.embed_query("fixture"))
        assert failure.value.code == code
        assert str(failure.value) == code.value


def test_bad_checksum_is_an_integrity_failure(tmp_path):
    (tmp_path / "config.json").write_text("{}")
    with pytest.raises(EmbeddingError) as failure:
        asyncio.run(BgeEmbedding(tmp_path).embed_query("fixture"))
    assert failure.value.code is EmbeddingErrorCode.MODEL_INTEGRITY_FAILED


def test_cancelled_call_holds_slot_until_inference_finishes():
    started = Event()
    allow_completion = Event()

    class SlowBackend(FakeBackend):
        def infer(self, batch):
            started.set()
            assert allow_completion.wait(5)
            return super().infer(batch)

    async def exercise():
        backend = SlowBackend()
        adapter = BgeEmbedding(Path("models"), loader=lambda *_: backend)
        active = asyncio.create_task(adapter.embed_query("first"))
        follower = None
        try:
            assert await asyncio.to_thread(started.wait, 5)
            active.cancel()
            with pytest.raises(asyncio.CancelledError):
                await active
            follower = asyncio.create_task(adapter.embed_query("second"))
            await asyncio.sleep(0)
            assert len(backend.texts) == 1
        finally:
            allow_completion.set()
        assert follower is not None
        await asyncio.wait_for(follower, 5)
        assert len(backend.batches) == 2

    asyncio.run(exercise())


@pytest.mark.skipif(
    not os.getenv("CONTEXTOPS_BGE_MODEL_DIR"),
    reason="requires explicitly provisioned BGE artifacts",
)
def test_real_offline_bge_embeddings_from_chunker():
    import resource

    directory = Path(os.environ["CONTEXTOPS_BGE_MODEL_DIR"])
    loads = []

    def timed_load(path, threads):
        started = perf_counter()
        backend = _load_backend(path, threads)
        loads.append(perf_counter() - started)
        return backend

    tokenizer = BgeTokenizer(directory / "tokenizer.json")
    chunker = DocumentChunker(tokenizer)
    context = BlockContext(("Café inventory",), (1,))
    fixtures = (
        "The warehouse inventory records stock counts for bolts, screws, and washers.",
        "Astronomers observe distant galaxies using an optical telescope.",
        "Résumé du café: 東京 warehouse staff check the inventory twice daily.",
    )
    texts = tuple(
        chunker.chunk(ParsedDocument(1, (Paragraph(context, text),)))[0].embedding_input
        for text in fixtures
    )

    async def exercise():
        adapter = BgeEmbedding(directory, loader=timed_load)
        vectors = await adapter.embed_documents(texts)
        prior = perf_counter()
        warm = await adapter.embed_documents((texts * 3)[:8])
        elapsed = perf_counter() - prior
        alone = (await adapter.embed_documents([texts[0]]))[0]
        query = await adapter.embed_query(
            "What items are recorded in the warehouse inventory?"
        )
        assert len(loads) == 1 and len(vectors) == 3 and len(warm) == 8
        assert all(
            len(vector) == 384 and isclose(hypot(*vector), 1, abs_tol=1e-6)
            for vector in (*vectors, *warm, alone, query)
        )
        assert alone == pytest.approx(vectors[0], abs=2e-5)
        for index, vector in enumerate(warm):
            assert vector == pytest.approx(vectors[index % 3], abs=2e-5)
        assert sum(a * b for a, b in zip(query, vectors[0], strict=True)) > sum(
            a * b for a, b in zip(query, vectors[1], strict=True)
        )
        assert len((await adapter.embed_documents(["test " * 510]))[0]) == 384
        with pytest.raises(EmbeddingError) as failure:
            await adapter.embed_documents(["test " * 511])
        assert failure.value.code == EmbeddingErrorCode.INPUT_TOO_LARGE
        print(
            f"BGE CPU threads=2 batch=8 cold load={loads[0]:.3f}s warm batch={elapsed:.3f}s "
            f"peak RSS={resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024:.0f} MiB"
        )

    asyncio.run(exercise())
