import asyncio
import os
import sys
from hashlib import file_digest
from importlib.util import find_spec
from pathlib import Path

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from contextops.modules.documents.bge_embedding import (
    BgeEmbedding,
    verify_bge_artifacts,
)
from contextops.modules.documents.bge_tokenizer import BgeTokenizer
from contextops.modules.documents.chunking import DocumentChunker
from contextops.modules.documents.docling_parser import DoclingParser
from contextops.modules.documents.ingestion import IngestDocument
from contextops.modules.documents.ingestion_postgres import PostgresIngestionIndex
from contextops.modules.documents.local_storage import LocalDocumentStorage
from contextops.shared.config import DispatcherSettings, WorkerSettings
from contextops.shared.database import (
    UnitOfWork,
    create_database_engine,
    create_session_factory,
)
from contextops.shared.jobs.application import recover_ingestion
from contextops.shared.jobs.ingestion_postgres import PostgresIngestionJobs

INGESTION_TASK = "contextops.ingestion.execute"
READINESS_KEY = "contextops:ingestion:05.06:ready"
_DOCLING_LAYOUT = "docling-project--docling-layout-heron"
_DOCLING_TABLES = "docling-project--docling-models/model_artifacts/tableformer/accurate"
_DOCLING_SHA256 = {
    f"{_DOCLING_LAYOUT}/config.json": "fdea30805ce2f5666b147fca941dcdd27ad468e27d6ed21902207d3da056a97d",
    f"{_DOCLING_LAYOUT}/preprocessor_config.json": "cd38cd59999e7a95d68e487fbe5132df3d4e5c32a0836add57e6126ba0c4eaf1",
    f"{_DOCLING_LAYOUT}/model.safetensors": "00333a43451945aaf89db8ca9c0a17e75d1537c17db60fdb91aa95f4c7929e0c",
    f"{_DOCLING_TABLES}/tm_config.json": "984e122ceb8ccf84d84c9d2882f6f2302a44b4f1e577babd6289892c36f3cffd",
    f"{_DOCLING_TABLES}/tableformer_accurate.safetensors": "2a7d6c924b3cd12fb99a09280ca9c33a89c5d60b93253617d2e088c1a40374d9",
}
log = structlog.get_logger(__name__)


def verify_worker(settings: WorkerSettings) -> Path:
    root = settings.ingestion_models_root
    if root is None or not root.is_absolute():
        raise RuntimeError("Ingestion requires an absolute model directory")
    if sys.platform != "linux" or not os.statvfs(root).f_flag & os.ST_RDONLY:
        raise RuntimeError("Ingestion requires a read-only model mount")
    if any(
        find_spec(name) is None
        for name in ("torch", "transformers", "tokenizers", "docling", "cv2")
    ):
        raise RuntimeError("Ingestion requires the locked parser extra")
    verify_bge_artifacts(root / "bge")
    for filename, digest in _DOCLING_SHA256.items():
        with (root / "docling" / filename).open("rb") as artifact:
            if file_digest(artifact, "sha256").hexdigest() != digest:
                raise RuntimeError("Ingestion Docling artifact verification failed")
    return root


def build_ingestion(
    uow: UnitOfWork, settings: WorkerSettings, root: Path
) -> IngestDocument:
    jobs = PostgresIngestionJobs(uow)
    return IngestDocument(
        jobs,
        PostgresIngestionIndex(uow, jobs),
        DoclingParser(
            LocalDocumentStorage(settings.document_storage_root), root / "docling"
        ),
        DocumentChunker(BgeTokenizer(root / "bge" / "tokenizer.json")),
        BgeEmbedding(root / "bge"),
    )


def readiness_client(settings: WorkerSettings | DispatcherSettings) -> Redis:
    return Redis(
        host=settings.valkey_host,
        port=settings.valkey_port,
        db=1,
        socket_connect_timeout=2,
        socket_timeout=2,
    )


async def _pause(stop: asyncio.Event, seconds: int) -> None:
    try:
        await asyncio.wait_for(stop.wait(), timeout=seconds)
    except TimeoutError:
        pass


async def run_worker_background(settings: WorkerSettings, stop: asyncio.Event) -> None:
    engine = create_database_engine(settings)
    jobs = PostgresIngestionJobs(UnitOfWork(create_session_factory(engine)))
    broker = readiness_client(settings)

    async def advertise() -> None:
        while not stop.is_set():
            try:
                async with engine.connect() as connection:
                    role = await connection.scalar(text("SELECT current_user"))
                if role == "contextops_worker":
                    await broker.set(READINESS_KEY, "1", ex=15)
            except (SQLAlchemyError, RedisError):
                log.warning("ingestion_worker_readiness_unavailable")
            await _pause(stop, 5)

    async def recover() -> None:
        while not stop.is_set():
            try:
                await recover_ingestion(jobs, stop)
            except SQLAlchemyError:
                log.warning("ingestion_recovery_unavailable")
                await _pause(stop, 30)

    try:
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(advertise())
            tasks.create_task(recover())
    finally:
        await broker.aclose()
        await engine.dispose()
