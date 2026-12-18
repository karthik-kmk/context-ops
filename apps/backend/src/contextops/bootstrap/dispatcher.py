import asyncio
import logging
import signal
from uuid import UUID

import structlog
from celery import Celery  # type: ignore[import-untyped]
from kombu.exceptions import OperationalError
from redis.exceptions import RedisError
from sqlalchemy import text

from contextops.bootstrap.ingestion import (
    INGESTION_TASK,
    READINESS_KEY,
    readiness_client,
)
from contextops.bootstrap.worker import (
    ACTION_READY,
    ACTION_TASK,
    INGESTION_QUEUE,
    KNOWLEDGE_READY,
    KNOWLEDGE_TASK,
    RESUME_READY,
    RESUME_TASK,
    JobReference,
    create_celery_app,
)
from contextops.shared.config import DispatcherSettings
from contextops.shared.database import (
    UnitOfWork,
    create_database_engine,
    create_session_factory,
)
from contextops.shared.jobs.application import Dispatcher, PublishFailed
from contextops.shared.jobs.outbox_postgres import PostgresOutbox


class CeleryPublisher:
    def __init__(self, app: Celery, task_name: str = INGESTION_TASK) -> None:
        self._app = app
        self._task_name = task_name

    async def publish(self, job_id: UUID) -> None:
        await asyncio.to_thread(self._send, job_id)

    def _send(self, job_id: UUID) -> None:
        payload = JobReference(schema_version=1, job_id=job_id).model_dump(mode="json")
        try:
            with self._app.connection_for_write(
                connect_timeout=2,
                transport_options={
                    **self._app.conf.broker_transport_options,
                    "socket_connect_timeout": 2,
                    "socket_timeout": 2,
                    "retry_on_timeout": False,
                },
            ) as connection:
                with connection.Producer() as producer:
                    self._app.send_task(
                        self._task_name,
                        args=[payload],
                        queue={
                            KNOWLEDGE_TASK: "interactive",
                            RESUME_TASK: "interactive",
                            ACTION_TASK: "actions",
                            INGESTION_TASK: INGESTION_QUEUE,
                        }[self._task_name],
                        producer=producer,
                        retry=False,
                    )
        except (OperationalError, OSError, TimeoutError) as exc:
            raise PublishFailed from exc


def check_broker(app: Celery) -> None:
    with app.connection_for_write(connect_timeout=2) as connection:
        connection.ensure_connection(max_retries=0)


async def run(settings: DispatcherSettings) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stop.set)
    app = create_celery_app(settings)
    engine = create_database_engine(settings)
    broker = readiness_client(settings)
    log = structlog.get_logger(__name__)
    try:
        async with engine.connect() as connection:
            if (
                await connection.scalar(text("SELECT current_user"))
                != "contextops_dispatcher"
            ):
                raise RuntimeError("Unexpected dispatcher database role")
        await asyncio.to_thread(check_broker, app)
        if not settings.ingestion_enabled:
            log.info("ingestion_dispatch_gated")
        if not (
            settings.ingestion_enabled
            or settings.interactive_enabled
            or settings.actions_enabled
        ):
            await stop.wait()
            return

        async def dispatch(queue: str, task: str, key: str) -> None:
            async def ready() -> bool:
                try:
                    return bool(await broker.exists(key))
                except RedisError:
                    return False

            outbox = PostgresOutbox(UnitOfWork(create_session_factory(engine)), queue)
            await Dispatcher(outbox, CeleryPublisher(app, task)).run(stop, ready=ready)

        async with asyncio.TaskGroup() as group:
            if settings.ingestion_enabled:
                group.create_task(
                    dispatch(INGESTION_QUEUE, INGESTION_TASK, READINESS_KEY)
                )
            if settings.actions_enabled:
                group.create_task(dispatch("actions", ACTION_TASK, ACTION_READY))
                if settings.interactive_enabled:
                    group.create_task(dispatch("resume", RESUME_TASK, RESUME_READY))
            if settings.interactive_enabled:
                group.create_task(
                    dispatch("interactive", KNOWLEDGE_TASK, KNOWLEDGE_READY)
                )
    finally:
        app.close()
        await broker.aclose()
        await engine.dispose()
        for signum in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(signum)
        log.info("dispatcher_stopped")


def main() -> None:
    settings = DispatcherSettings.model_validate({})
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            logging.getLevelNamesMapping()[settings.log_level]
        ),
    )
    asyncio.run(run(settings))


if __name__ == "__main__":
    main()
