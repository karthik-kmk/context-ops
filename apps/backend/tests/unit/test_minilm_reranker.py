import asyncio
import os
from pathlib import Path
from threading import Event
from time import perf_counter

import pytest

from contextops.modules.retrieval.minilm import MiniLMReranker, _load_backend, _pairs
from contextops.modules.retrieval.reranking import (
    RerankerInputError,
    RerankerIntegrityError,
    RerankerOutputError,
    RerankerUnavailable,
    RerankPassage,
)

PASSAGE = RerankPassage("Warehouse", "Check the forklift brakes and tires.")


@pytest.fixture
def anyio_backend():
    return "asyncio"


class Backend:
    cls_id = 101
    sep_id = 102

    def __init__(self):
        self.batch_sizes = []

    def encode(self, text):
        return tuple(int(word) if word.isdigit() else 999 for word in text.split())

    def infer(self, pairs):
        self.batch_sizes.append(len(pairs))
        return tuple(float(pair.input_ids[-2]) for pair in pairs)


def test_pair_boundaries_and_source_text_are_preserved():
    body = " ".join(map(str, range(1000, 2000)))
    heading = "9 " * 100
    passage = RerankPassage(heading, body)
    (pair,) = _pairs(Backend(), "10 11", (passage,))
    assert len(pair.input_ids) == len(pair.token_type_ids) == 512
    assert pair.input_ids[:4] == (101, 10, 11, 102)
    assert pair.input_ids[4:68] == (9,) * 64
    assert pair.input_ids[68:-1] == tuple(range(1000, 1443))
    assert pair.input_ids[-1] == 102
    assert pair.token_type_ids == (0,) * 4 + (1,) * 508
    (boundary,) = _pairs(Backend(), "1 " * 508, (passage,))
    assert boundary.input_ids[-3:] == (102, 1000, 102)
    with pytest.raises(RerankerInputError):
        _pairs(Backend(), "1 " * 509, (passage,))
    assert passage.content is body and passage.heading is heading


@pytest.mark.anyio
async def test_batch_order_candidate_cap_empty_and_model_reuse():
    backend = Backend()
    calls = []

    def load(directory, threads):
        calls.append((directory, threads))
        return backend

    model = MiniLMReranker(Path("models"), loader=load)
    assert await model.score("1", ()) == () and calls == []
    inputs = tuple(RerankPassage("", str(i)) for i in range(20))
    assert await model.score("1", inputs) == tuple(map(float, range(20)))
    assert await model.score("2", inputs[:1]) == (0.0,)
    assert backend.batch_sizes == [8, 8, 4, 1]
    assert calls == [(Path("models"), 2)]
    with pytest.raises(RerankerInputError):
        await model.score("1", (*inputs, PASSAGE))


@pytest.mark.anyio
@pytest.mark.parametrize("scores", [(), (float("nan"),), (float("inf"),), (1.0, 2.0)])
async def test_invalid_scores(scores):
    class InvalidBackend(Backend):
        def infer(self, pairs):
            return scores

    model = MiniLMReranker(Path("models"), loader=lambda *_: InvalidBackend())
    with pytest.raises(RerankerOutputError):
        await model.score("query", (PASSAGE,))


@pytest.mark.anyio
async def test_cancelled_native_work_retains_its_slot():
    started, release = Event(), Event()
    calls = []

    class SlowBackend(Backend):
        def infer(self, pairs):
            calls.append(len(pairs))
            started.set()
            assert release.wait(5)
            return super().infer(pairs)

    model = MiniLMReranker(Path("models"), loader=lambda *_: SlowBackend())
    first = asyncio.create_task(model.score("1", (PASSAGE,)))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        second = asyncio.create_task(model.score("2", (PASSAGE,)))
        await asyncio.sleep(0)
        assert not second.done() and calls == [1]
    finally:
        release.set()
    async with asyncio.timeout(5):
        assert await second == (999.0,)
    assert calls == [1, 1]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "error, expected",
    [
        (FileNotFoundError(), RerankerUnavailable),
        (RerankerIntegrityError(), RerankerIntegrityError),
        (TypeError(), TypeError),
    ],
)
async def test_model_load_failure_classification(error, expected):
    def load(*_):
        raise error

    with pytest.raises(expected):
        await MiniLMReranker(Path("models"), loader=load).score("query", (PASSAGE,))


@pytest.mark.skipif(
    not os.getenv("CONTEXTOPS_MINILM_DIR"),
    reason="requires approved pinned MiniLM artifacts",
)
@pytest.mark.anyio
async def test_offline_pinned_minilm():
    load_times = []

    def timed_load(path, threads):
        start = perf_counter()
        backend = _load_backend(path, threads)
        load_times.append(perf_counter() - start)
        return backend

    model = MiniLMReranker(Path(os.environ["CONTEXTOPS_MINILM_DIR"]), loader=timed_load)
    await model.warm_up()
    query = "What should I inspect on a forklift before starting a shift?"
    unrelated = RerankPassage(
        "Astronomy", "Track distant planets by measuring starlight."
    )
    fixture = (unrelated, PASSAGE)
    batch = await model.score(query, fixture)
    single = [(await model.score(query, (passage,)))[0] for passage in fixture]
    assert batch == pytest.approx(single, abs=2e-5)
    assert batch[1] > batch[0]
    long = RerankPassage("Warehouse " * 300, PASSAGE.content * 3000)
    assert len(await model.score(query, (long,))) == 1
    with pytest.raises(RerankerInputError):
        await model.score("a " * 509, (PASSAGE,))
    start = perf_counter()
    scores = await model.score(query, fixture * 10)
    warm_ms = (perf_counter() - start) * 1000
    assert len(scores) == 20
    (load,) = load_times
    peak_mib = int(Path("/sys/fs/cgroup/memory.peak").read_text()) / 1024**2
    print(
        f"MiniLM load {load:.3f}s; warm 20 pairs {warm_ms:.2f}ms; peak container memory {peak_mib:.1f} MiB; scores {batch}"
    )


@pytest.mark.skipif(
    not os.getenv("CONTEXTOPS_MINILM_BAD_DIR"),
    reason="requires read-only tampered fixture",
)
@pytest.mark.anyio
async def test_offline_checkpoint_rejects_bad_checksum():
    with pytest.raises(RerankerIntegrityError, match="checksum mismatch"):
        await MiniLMReranker(Path(os.environ["CONTEXTOPS_MINILM_BAD_DIR"])).score(
            "query", (PASSAGE,)
        )
