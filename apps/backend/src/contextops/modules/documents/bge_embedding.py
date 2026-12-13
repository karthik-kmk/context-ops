import asyncio
import json
import os
from collections.abc import Callable, Sequence
from functools import partial
from hashlib import file_digest, sha256
from importlib import import_module
from math import hypot, isfinite
from pathlib import Path
from typing import Any, Protocol, cast

from contextops.shared.embedding import (
    EmbeddingError,
    EmbeddingErrorCode,
    EmbeddingModel,
    EmbeddingVector,
)

from .bge_tokenizer import BGE_TOKENIZER_REVISION, BgeTokenizer

BGE_MODEL = EmbeddingModel(
    name="BAAI/bge-small-en-v1.5",
    revision=BGE_TOKENIZER_REVISION,
    dimensions=384,
    max_input_tokens=512,
    input_format="bge-small-en-v1.5-cls-l2-v1",
)
QUERY_INSTRUCTION = "Represent this sentence for searching relevant passages: "
_MAX_DOCUMENTS = 256
_MAX_INPUT_CHARS = 32_768
_TOKENIZER_SHA256 = "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66"
_WEIGHTS_SHA256 = "3c9f31665447c8911517620762200d2245a2518d6e7208acc78cd9db317e21ad"
_CONFIG_SHA256 = "094f8e891b932f2000c92cfc663bac4c62069f5d8af5b5278c4306aef3084750"


class _Backend(Protocol):
    def encode(self, text: str) -> tuple[int, ...]: ...

    def infer(self, batch: list[tuple[int, ...]]) -> list[list[float]]: ...


class _TorchBackend:
    def __init__(self, tokenizer: BgeTokenizer, torch: Any, model: Any) -> None:
        self._tokenizer = tokenizer
        self._torch = torch
        self._model = model

    def encode(self, text: str) -> tuple[int, ...]:
        return self._tokenizer.encode(text)

    def infer(self, batch: list[tuple[int, ...]]) -> list[list[float]]:
        width = max(map(len, batch))
        ids = [row + (0,) * (width - len(row)) for row in batch]
        attention = [(1,) * len(row) + (0,) * (width - len(row)) for row in batch]
        torch = self._torch
        with torch.inference_mode():
            output = self._model(
                input_ids=torch.tensor(ids, dtype=torch.long, device="cpu"),
                attention_mask=torch.tensor(attention, dtype=torch.long, device="cpu"),
            )
            return cast(list[list[float]], output.last_hidden_state[:, 0, :].tolist())


class ModelIntegrityError(ValueError):
    pass


def _verify_file(path: Path, size: int, expected: str) -> None:
    with path.open("rb") as file:
        if (
            os.fstat(file.fileno()).st_size != size
            or file_digest(file, "sha256").hexdigest() != expected
        ):
            raise ModelIntegrityError("Model artifact checksum mismatch")


def verify_bge_tokenizer(path: Path) -> None:
    _verify_file(path, 711_396, _TOKENIZER_SHA256)


def verify_bge_artifacts(directory: Path) -> bytes:
    missing: FileNotFoundError | None = None
    config_bytes = b""
    try:
        with (directory / "config.json").open("rb") as file:
            config_bytes = file.read(744)
        if sha256(config_bytes).hexdigest() != _CONFIG_SHA256:
            raise ModelIntegrityError("Model configuration checksum mismatch")
    except FileNotFoundError as exc:
        missing = exc
    verify_bge_tokenizer(directory / "tokenizer.json")
    try:
        _verify_file(directory / "model.safetensors", 133_466_304, _WEIGHTS_SHA256)
    except FileNotFoundError as exc:
        missing = exc
    if missing is not None:
        raise missing
    return config_bytes


def _load_backend(
    directory: Path, threads: int, *, tokenizer: BgeTokenizer | None = None
) -> _Backend:
    config_bytes = verify_bge_artifacts(directory)
    if tokenizer is None:
        tokenizer = BgeTokenizer(directory / "tokenizer.json")
    torch = import_module("torch")
    transformers = import_module("transformers")
    torch.set_num_threads(threads)
    config = transformers.BertConfig.from_dict(json.loads(config_bytes))
    model, loading = transformers.BertModel.from_pretrained(
        str(directory),
        config=config,
        local_files_only=True,
        use_safetensors=True,
        output_loading_info=True,
        add_pooling_layer=False,
    )
    if (
        loading.get("missing_keys")
        or loading.get("mismatched_keys")
        or loading.get("error_msgs")
    ):
        raise ModelIntegrityError("BGE checkpoint is incomplete")
    model.to(device="cpu", dtype=torch.float32)
    model.eval()
    return _TorchBackend(tokenizer, torch, model)


class BgeEmbedding:
    """Process-local adapter. Active requests retain their slot until CPU work ends."""

    def __init__(
        self,
        directory: Path,
        *,
        batch_size: int = 8,
        cpu_threads: int = 2,
        loader: Callable[[Path, int], _Backend] | None = None,
        tokenizer: BgeTokenizer | None = None,
    ) -> None:
        if type(batch_size) is not int or not 1 <= batch_size <= 16:
            raise ValueError("Embedding batch size must be between 1 and 16")
        if type(cpu_threads) is not int or not 1 <= cpu_threads <= 4:
            raise ValueError("Embedding CPU threads must be between 1 and 4")
        self._directory = directory
        self._batch_size = batch_size
        self._cpu_threads = cpu_threads
        self._loader = loader or partial(_load_backend, tokenizer=tokenizer)
        self._backend: _Backend | None = None
        self._pid: int | None = None
        self._slot = asyncio.Lock()

    @property
    def identity(self) -> EmbeddingModel:
        return BGE_MODEL

    async def wait_idle(self) -> None:
        async with self._slot:
            pass

    async def embed_documents(
        self, inputs: Sequence[str]
    ) -> tuple[EmbeddingVector, ...]:
        if isinstance(inputs, (str, bytes)):
            raise EmbeddingError(EmbeddingErrorCode.INVALID_INPUT)
        if len(inputs) > _MAX_DOCUMENTS:
            raise EmbeddingError(EmbeddingErrorCode.INPUT_TOO_LARGE)
        texts = tuple(inputs)
        for text in texts:
            self._validate_text(text)
        return await self._embed(texts) if texts else ()

    async def embed_query(self, query: str) -> EmbeddingVector:
        self._validate_text(query)
        (vector,) = await self._embed((QUERY_INSTRUCTION + query,))
        return vector

    @staticmethod
    def _validate_text(text: str) -> None:
        if not isinstance(text, str):
            raise EmbeddingError(EmbeddingErrorCode.INVALID_INPUT)
        if len(text) > _MAX_INPUT_CHARS:
            raise EmbeddingError(EmbeddingErrorCode.INPUT_TOO_LARGE)
        if not text.strip():
            raise EmbeddingError(EmbeddingErrorCode.INVALID_INPUT)

    async def _embed(self, texts: tuple[str, ...]) -> tuple[EmbeddingVector, ...]:
        pid = os.getpid()
        if self._pid is not None and self._pid != pid:
            raise EmbeddingError(EmbeddingErrorCode.MODEL_UNAVAILABLE)
        self._pid = pid
        await self._slot.acquire()
        task = asyncio.create_task(asyncio.to_thread(self._run, texts))

        def release(completed: asyncio.Task[tuple[EmbeddingVector, ...]]) -> None:
            self._slot.release()
            if not completed.cancelled():
                completed.exception()

        task.add_done_callback(release)
        return await asyncio.shield(task)

    def _run(self, texts: tuple[str, ...]) -> tuple[EmbeddingVector, ...]:
        backend = self._backend
        if backend is None:
            try:
                backend = self._loader(self._directory, self._cpu_threads)
            except ModelIntegrityError:
                raise EmbeddingError(
                    EmbeddingErrorCode.MODEL_INTEGRITY_FAILED
                ) from None
            except Exception:
                raise EmbeddingError(EmbeddingErrorCode.MODEL_UNAVAILABLE) from None
            self._backend = backend

        try:
            encoded = [backend.encode(text) for text in texts]
            if any(len(row) < 3 for row in encoded):
                raise EmbeddingError(EmbeddingErrorCode.INVALID_INPUT)
            if any(len(row) > self.identity.max_input_tokens for row in encoded):
                raise EmbeddingError(EmbeddingErrorCode.INPUT_TOO_LARGE)
            result: list[EmbeddingVector] = []
            for start in range(0, len(encoded), self._batch_size):
                batch = encoded[start : start + self._batch_size]
                vectors = backend.infer(batch)
                if len(vectors) != len(batch):
                    raise EmbeddingError(EmbeddingErrorCode.INVALID_OUTPUT)
                result.extend(self._normalize(vector) for vector in vectors)
            return tuple(result)
        except EmbeddingError:
            raise
        except Exception:
            raise EmbeddingError(EmbeddingErrorCode.INFERENCE_FAILED) from None

    def _normalize(self, vector: list[float]) -> EmbeddingVector:
        if len(vector) != self.identity.dimensions or not all(map(isfinite, vector)):
            raise EmbeddingError(EmbeddingErrorCode.INVALID_OUTPUT)
        norm = hypot(*vector)
        if not isfinite(norm) or norm == 0:
            raise EmbeddingError(EmbeddingErrorCode.INVALID_OUTPUT)
        return tuple(value / norm for value in vector)
