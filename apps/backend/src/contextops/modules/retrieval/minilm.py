import asyncio
import json
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import file_digest
from importlib import import_module
from math import isfinite
from pathlib import Path
from typing import Any, Protocol

from .domain import MAX_CANDIDATE_LIMIT, MAX_QUERY_LENGTH
from .reranking import (
    RerankerInputError,
    RerankerIntegrityError,
    RerankerOutputError,
    RerankerUnavailable,
    RerankPassage,
)

MINILM_REVISION = "233902d25c440f23af6f7d6e94d2946bac0bee0a"
_ARTIFACTS = {
    "config.json": (
        794,
        "380e02c93f431831be65d99a4e7e5f67c133985bf2e77d9d4eba46847190bacc",
    ),
    "tokenizer.json": (
        711396,
        "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66",
    ),
    "model.safetensors": (
        90870598,
        "821d1aa69520101d6e0737f78a042ae25b19e5cb9160701909d10434f4aeb0ae",
    ),
}
_PAIR_LIMIT = 512
_HEADING_CHAR_LIMIT = 1024
_PASSAGE_CHAR_LIMIT = 16_384


@dataclass(frozen=True, slots=True)
class _Pair:
    input_ids: tuple[int, ...]
    token_type_ids: tuple[int, ...]


class _Backend(Protocol):
    @property
    def cls_id(self) -> int: ...

    @property
    def sep_id(self) -> int: ...

    def encode(self, text: str) -> tuple[int, ...]: ...

    def infer(self, pairs: tuple[_Pair, ...]) -> tuple[float, ...]: ...


def _pairs(
    backend: _Backend, query: str, passages: tuple[RerankPassage, ...]
) -> tuple[_Pair, ...]:
    query_ids = backend.encode(query)
    remaining = _PAIR_LIMIT - len(query_ids) - 3
    if not query_ids or remaining < 1:
        raise RerankerInputError(
            "Query does not fit with a passage in the MiniLM pair budget"
        )
    prefix = (backend.cls_id, *query_ids, backend.sep_id)
    pairs = []
    for passage in passages:
        heading = backend.encode(passage.heading[:_HEADING_CHAR_LIMIT])[
            : min(64, remaining // 4)
        ]
        body = backend.encode(passage.content[:_PASSAGE_CHAR_LIMIT])[
            : remaining - len(heading)
        ]
        passage_ids = (*heading, *body, backend.sep_id)
        pairs.append(
            _Pair(prefix + passage_ids, (0,) * len(prefix) + (1,) * len(passage_ids))
        )
    return tuple(pairs)


class _TorchBackend:
    def __init__(self, tokenizer: Any, model: Any, torch: Any) -> None:
        self._tokenizer = tokenizer
        self._model = model
        self._torch = torch
        cls_id, sep_id, pad_id = (
            tokenizer.token_to_id(token) for token in ("[CLS]", "[SEP]", "[PAD]")
        )
        if (cls_id, sep_id, pad_id) != (101, 102, 0):
            raise RerankerIntegrityError(
                "MiniLM tokenizer has unexpected special tokens"
            )
        self.cls_id: int = cls_id
        self.sep_id: int = sep_id

    def encode(self, text: str) -> tuple[int, ...]:
        return tuple(self._tokenizer.encode(text, add_special_tokens=False).ids)

    def infer(self, pairs: tuple[_Pair, ...]) -> tuple[float, ...]:
        torch = self._torch
        width = max(len(pair.input_ids) for pair in pairs)
        padding = [width - len(pair.input_ids) for pair in pairs]
        with torch.inference_mode():
            output = self._model(
                input_ids=torch.tensor(
                    [
                        pair.input_ids + (0,) * pad
                        for pair, pad in zip(pairs, padding, strict=True)
                    ]
                ),
                attention_mask=torch.tensor(
                    [
                        (1,) * len(pair.input_ids) + (0,) * pad
                        for pair, pad in zip(pairs, padding, strict=True)
                    ]
                ),
                token_type_ids=torch.tensor(
                    [
                        pair.token_type_ids + (0,) * pad
                        for pair, pad in zip(pairs, padding, strict=True)
                    ]
                ),
            ).logits
        if tuple(output.shape) != (len(pairs), 1):
            raise RerankerOutputError("MiniLM returned an unexpected logit shape")
        return tuple(output[:, 0].tolist())


def _load_backend(directory: Path, threads: int) -> _Backend:
    if sys.platform != "linux" or not os.statvfs(directory).f_flag & os.ST_RDONLY:
        raise RerankerIntegrityError("MiniLM artifacts require a read-only Linux mount")
    config_bytes = b""
    missing: FileNotFoundError | None = None
    for name, (size, digest) in _ARTIFACTS.items():
        try:
            with (directory / name).open("rb") as artifact:
                if (
                    os.fstat(artifact.fileno()).st_size != size
                    or file_digest(artifact, "sha256").hexdigest() != digest
                ):
                    raise RerankerIntegrityError("MiniLM artifact checksum mismatch")
                if name == "config.json":
                    artifact.seek(0)
                    config_bytes = artifact.read(size)
        except FileNotFoundError as exc:
            missing = exc
    if missing is not None:
        raise missing
    torch = import_module("torch")
    transformers = import_module("transformers")
    tokenizer = import_module("tokenizers").Tokenizer.from_file(
        str(directory / "tokenizer.json")
    )
    tokenizer.no_padding()
    tokenizer.no_truncation()
    config = transformers.BertConfig.from_dict(json.loads(config_bytes))
    if config.max_position_embeddings != _PAIR_LIMIT or config.num_labels != 1:
        raise RerankerIntegrityError(
            "MiniLM configuration has unexpected input or output limits"
        )
    torch.set_num_threads(threads)
    model, loading = transformers.BertForSequenceClassification.from_pretrained(
        str(directory),
        config=config,
        local_files_only=True,
        use_safetensors=True,
        output_loading_info=True,
    )
    if (
        loading.get("missing_keys")
        or loading.get("mismatched_keys")
        or loading.get("error_msgs")
    ):
        raise RerankerIntegrityError("MiniLM checkpoint is incomplete")
    model.to(device="cpu", dtype=torch.float32)
    model.eval()
    return _TorchBackend(tokenizer, model, torch)


class MiniLMReranker:
    def __init__(
        self,
        directory: Path,
        *,
        batch_size: int = 8,
        cpu_threads: int = 2,
        loader: Callable[[Path, int], _Backend] = _load_backend,
    ) -> None:
        if type(batch_size) is not int or not 1 <= batch_size <= 16:
            raise ValueError("MiniLM batch size must be between 1 and 16")
        if type(cpu_threads) is not int or not 1 <= cpu_threads <= 4:
            raise ValueError("MiniLM CPU threads must be between 1 and 4")
        self._directory = directory
        self._batch_size = batch_size
        self._threads = cpu_threads
        self._loader = loader
        self._backend: _Backend | None = None
        self._pid: int | None = None
        self._slot = asyncio.Lock()

    async def warm_up(self) -> None:
        await self.score(
            "Local model warm-up", (RerankPassage("", "Synthetic warm-up passage"),)
        )

    async def wait_idle(self) -> None:
        async with self._slot:
            pass

    async def score(
        self, query: str, passages: tuple[RerankPassage, ...]
    ) -> tuple[float, ...]:
        if (
            not isinstance(query, str)
            or not query.strip()
            or len(query) > MAX_QUERY_LENGTH
        ):
            raise RerankerInputError("Invalid reranking query")
        if len(passages) > MAX_CANDIDATE_LIMIT:
            raise RerankerInputError("Too many reranking passages")
        if not passages:
            return ()
        pid = os.getpid()
        if self._pid is not None and pid != self._pid:
            raise RerankerIntegrityError(
                "MiniLM must be initialized in the serving process"
            )
        self._pid = pid
        await self._slot.acquire()
        task = asyncio.create_task(asyncio.to_thread(self._run, query, passages))

        def release(completed: asyncio.Task[tuple[float, ...]]) -> None:
            self._slot.release()
            if not completed.cancelled():
                completed.exception()

        task.add_done_callback(release)
        return await asyncio.shield(task)

    def _run(
        self, query: str, passages: tuple[RerankPassage, ...]
    ) -> tuple[float, ...]:
        backend = self._backend
        if backend is None:
            try:
                backend = self._loader(self._directory, self._threads)
            except (FileNotFoundError, ImportError):
                raise RerankerUnavailable("Local MiniLM model is unavailable") from None
            self._backend = backend
        pairs = _pairs(backend, query, passages)
        scores: list[float] = []
        for start in range(0, len(pairs), self._batch_size):
            batch = pairs[start : start + self._batch_size]
            result = backend.infer(batch)
            if len(result) != len(batch) or not all(map(isfinite, result)):
                raise RerankerOutputError("MiniLM returned invalid scores")
            scores.extend(result)
        return tuple(scores)
