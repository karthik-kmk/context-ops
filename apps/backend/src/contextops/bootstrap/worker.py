from asyncio import Event, Runner
from collections.abc import Coroutine
from threading import Thread
from typing import Annotated, Any, TypeVar
from uuid import UUID

from celery import Celery  # type: ignore[import-untyped]
from celery.signals import (  # type: ignore[import-untyped]
    worker_process_init,
    worker_process_shutdown,
)
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncEngine

from contextops.bootstrap.ingestion import (
    INGESTION_TASK,
    build_ingestion,
    run_worker_background,
    verify_worker,
)
from contextops.modules.documents.ingestion import IngestDocument
from contextops.shared.config import DispatcherSettings, WorkerSettings
from contextops.shared.database import (
    UnitOfWork,
    create_database_engine,
    create_session_factory,
)

INGESTION_QUEUE = "ingestion"
ACTION_TASK = "contextops.actions.execute"
ACTION_READY = "contextops:actions:12.03:ready"
RESUME_TASK = "contextops.interactive.resume"
RESUME_READY = "contextops:interactive:resume:12.03:ready"
KNOWLEDGE_TASK = "contextops.interactive.knowledge"
KNOWLEDGE_READY = "contextops:interactive:knowledge:08.04:ready"
QUEUES = (INGESTION_QUEUE, "interactive", "actions", "maintenance")
T = TypeVar("T")


class JobReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    schema_version: Annotated[int, Field(strict=True, ge=1, le=1)]
    job_id: UUID


def create_celery_app(settings: WorkerSettings | DispatcherSettings) -> Celery:
    broker_url = URL.create(
        "redis", host=settings.valkey_host, port=settings.valkey_port, database="1"
    ).render_as_string()
    app = Celery("contextops", broker=broker_url, set_as_current=False)
    app.conf.update(
        accept_content=["json"],
        task_serializer="json",
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        task_ignore_result=True,
        result_backend=None,
        broker_connection_retry_on_startup=True,
        broker_transport_options={"visibility_timeout": 3600},
        task_queues={
            queue: {"exchange": queue, "exchange_type": "direct", "routing_key": queue}
            for queue in QUEUES
        },
        task_routes={f"contextops.{queue}.*": {"queue": queue} for queue in QUEUES},
        task_default_queue=INGESTION_QUEUE,
        task_create_missing_queues=False,
        worker_enable_remote_control=False,
    )
    return app


class WorkerRuntime:
    def __init__(self, settings: WorkerSettings) -> None:
        self._settings = settings
        self._runner: Runner | None = None
        self._engine: AsyncEngine | None = None
        self._unit_of_work: UnitOfWork | None = None
        self._background: Thread | None = None
        self._stop_background = Event()
        self._background_runner: Runner | None = None

    def start(self, **_: object) -> None:
        if self._runner is not None:
            raise RuntimeError("Worker runtime is already initialized")
        runner = Runner()
        try:
            engine = runner.run(self._open_engine())
        except BaseException:
            runner.close()
            raise
        self._runner = runner
        self._engine = engine
        self._unit_of_work = UnitOfWork(create_session_factory(engine))
        if self._settings.ingestion_enabled:
            background = Runner()
            background.get_loop()
            self._background_runner = background
            self._background = Thread(
                target=self._run_background, args=(background,), daemon=True
            )
            self._background.start()

    def _run_background(self, runner: Runner) -> None:
        runner.run(run_worker_background(self._settings, self._stop_background))

    async def _open_engine(self) -> AsyncEngine:
        # Pool connections are opened on demand by the child's tasks.
        return create_database_engine(self._settings)

    @property
    def unit_of_work(self) -> UnitOfWork:
        if self._unit_of_work is None:
            raise RuntimeError("Worker runtime is not initialized")
        return self._unit_of_work

    def run(self, work: Coroutine[Any, Any, T]) -> T:
        if self._runner is None:
            work.close()
            raise RuntimeError("Worker runtime is not initialized")
        return self._runner.run(work)

    def close(self, **_: object) -> None:
        runner, engine = self._runner, self._engine
        if runner is None or engine is None:
            return
        if self._background is not None and self._background_runner is not None:
            background = self._background_runner
            if self._background.is_alive():
                background.get_loop().call_soon_threadsafe(self._stop_background.set)
            self._background.join()
            background.close()
        self._runner = None
        self._engine = None
        self._unit_of_work = None
        try:
            runner.run(engine.dispose())
        finally:
            runner.close()


def run_ingestion_worker(
    app: Celery, settings: WorkerSettings, runtime: WorkerRuntime
) -> None:
    worker_process_init.connect(runtime.start, weak=False)
    worker_process_shutdown.connect(runtime.close, weak=False)
    try:
        app.worker_main(
            [
                "worker",
                "--pool=prefork",
                "--concurrency=1",
                f"--queues={INGESTION_QUEUE}",
                f"--loglevel={settings.log_level}",
                "--without-gossip",
                "--without-mingle",
            ]
        )
    finally:
        worker_process_init.disconnect(runtime.start)
        worker_process_shutdown.disconnect(runtime.close)


def main() -> None:
    settings = WorkerSettings.model_validate({})
    if not settings.ingestion_enabled:
        print("ingestion_worker_gated", flush=True)
        return
    root = verify_worker(settings)
    app = create_celery_app(settings)
    runtime = WorkerRuntime(settings)
    handler: IngestDocument | None = None

    def ingest(payload: object) -> None:
        nonlocal handler
        try:
            reference = JobReference.model_validate(payload)
        except ValidationError:
            return
        if handler is None:
            handler = build_ingestion(runtime.unit_of_work, settings, root)
        runtime.run(handler.run(reference.job_id))

    app.task(ingest, name=INGESTION_TASK, lazy=False, shared=False)
    run_ingestion_worker(app, settings, runtime)


if __name__ == "__main__":
    main()
