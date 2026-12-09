from asyncio import Runner
from collections.abc import Coroutine
from typing import Annotated, Any, TypeVar
from uuid import UUID

from celery import Celery  # type: ignore[import-untyped]
from celery.signals import (  # type: ignore[import-untyped]
    worker_process_init,
    worker_process_shutdown,
)
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncEngine

from contextops.shared.config import DispatcherSettings, WorkerSettings
from contextops.shared.database import (
    UnitOfWork,
    create_database_engine,
    create_session_factory,
)

INGESTION_QUEUE = "ingestion"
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
    run_ingestion_worker(create_celery_app(settings), settings, WorkerRuntime(settings))


if __name__ == "__main__":
    main()
