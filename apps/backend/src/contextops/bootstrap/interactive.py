"""Dedicated single-consumer knowledge worker with one long-lived async runtime."""

import asyncio
from contextlib import AsyncExitStack
from secrets import token_bytes, token_hex
from threading import Thread

import structlog
from celery import Celery  # type: ignore[import-untyped]
from celery.signals import worker_ready  # type: ignore[import-untyped]
from pydantic import ValidationError
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from contextops.bootstrap.ingestion import readiness_client
from contextops.bootstrap.llm import LLMSettings, open_llm
from contextops.bootstrap.retrieval import open_knowledge_search
from contextops.bootstrap.worker import (
    KNOWLEDGE_READY,
    KNOWLEDGE_TASK,
    JobReference,
    create_celery_app,
)
from contextops.modules.agent.conversation import ConversationalAnswer, QueryResolver
from contextops.modules.agent.execution import KnowledgeWorker
from contextops.modules.retrieval.answer import AnswerQuestion
from contextops.modules.retrieval.postgres import PostgresEvidenceRevalidator
from contextops.modules.retrieval.prompt import PromptBuilder
from contextops.shared.config import InteractiveSettings
from contextops.shared.database import (
    UnitOfWork,
    create_database_engine,
    create_session_factory,
)

log = structlog.get_logger(__name__)


async def build(
    settings: InteractiveSettings, resources: AsyncExitStack
) -> KnowledgeWorker:
    engine = create_database_engine(settings)
    resources.push_async_callback(engine.dispose)
    uow = UnitOfWork(create_session_factory(engine))
    search = await open_knowledge_search(settings, uow, resources)
    provider = await resources.enter_async_context(open_llm(LLMSettings()))
    builder = PromptBuilder()
    return KnowledgeWorker(
        uow,
        ConversationalAnswer(
            uow,
            token_bytes(32),
            QueryResolver(provider, search, builder),
            AnswerQuestion(search, builder, provider, PostgresEvidenceRevalidator(uow)),
        ),
    )


async def maintain(
    settings: InteractiveSettings, worker: KnowledgeWorker, ready: asyncio.Event
) -> None:
    await ready.wait()
    broker = readiness_client(settings)
    token = token_hex(16)

    async def advertise() -> None:
        while True:
            try:
                async with worker.uow.unscoped() as session:
                    role = await session.scalar(text("SELECT current_user"))
                if role == "contextops_worker":
                    await broker.set(KNOWLEDGE_READY, token, ex=15)
            except (SQLAlchemyError, RedisError):
                log.warning("knowledge_readiness_unavailable")
            await asyncio.sleep(5)

    try:
        async with asyncio.TaskGroup() as group:
            group.create_task(advertise())
            while True:
                try:
                    await worker.recover()
                except SQLAlchemyError:
                    log.warning("knowledge_recovery_unavailable")
                await asyncio.sleep(30)
    finally:
        try:
            await broker.eval(
                "if redis.call('GET',KEYS[1]) == ARGV[1] then return redis.call('DEL',KEYS[1]) end return 0",
                1,
                KNOWLEDGE_READY,
                token,
            )
        except RedisError:
            pass
        await broker.aclose()


def register(
    app: Celery, worker: KnowledgeWorker, loop: asyncio.AbstractEventLoop
) -> None:
    def execute(payload: object) -> None:
        try:
            reference = JobReference.model_validate(payload)
        except ValidationError:
            return
        try:
            asyncio.run_coroutine_threadsafe(
                worker.run(reference.job_id), loop
            ).result()
        except Exception:
            # Lease recovery or lost-delivery scans will recheck the persisted state.
            log.error("knowledge_task_interrupted", job_id=str(reference.job_id))

    app.task(execute, name=KNOWLEDGE_TASK, lazy=False, shared=False)


def main() -> None:
    settings = InteractiveSettings.model_validate({})
    if not settings.interactive_enabled:
        return
    with asyncio.Runner() as runner, create_celery_app(settings) as app:
        resources = AsyncExitStack()
        try:
            worker = runner.run(build(settings, resources))
            loop = runner.get_loop()
            ready = asyncio.Event()

            def started(**kwargs: object) -> None:
                loop.call_soon_threadsafe(ready.set)

            register(app, worker, loop)
            worker_ready.connect(started, weak=False)
            pending = loop.create_task(maintain(settings, worker, ready))
            thread = Thread(target=loop.run_forever)
            thread.start()
            try:
                app.worker_main(
                    [
                        "worker",
                        "--pool=solo",
                        "--concurrency=1",
                        "--queues=interactive",
                        "--without-gossip",
                        "--without-mingle",
                        f"--loglevel={settings.log_level}",
                    ]
                )
            finally:
                worker_ready.disconnect(started)
                loop.call_soon_threadsafe(loop.stop)
                thread.join()
                pending.cancel()

                async def drain() -> None:
                    await asyncio.gather(pending, return_exceptions=True)

                runner.run(drain())
        finally:
            runner.run(resources.aclose())


if __name__ == "__main__":
    main()
