"""Interactive knowledge and agent jobs on a single long-lived async runtime."""

import asyncio
from contextlib import AsyncExitStack
from secrets import token_bytes, token_hex
from threading import Thread

import httpx
import structlog
from celery import Celery  # type: ignore[import-untyped]
from celery.signals import worker_ready  # type: ignore[import-untyped]
from psycopg.conninfo import make_conninfo
from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from contextops.bootstrap.ingestion import readiness_client
from contextops.bootstrap.llm import LLMSettings, open_llm
from contextops.bootstrap.retrieval import open_knowledge_search
from contextops.bootstrap.worker import (
    ACTION_READY,
    ACTION_TASK,
    KNOWLEDGE_READY,
    KNOWLEDGE_TASK,
    RESUME_READY,
    RESUME_TASK,
    JobReference,
    create_celery_app,
)
from contextops.modules.actions.gmail_write import GmailWriter
from contextops.modules.actions.worker import ActionWorker
from contextops.modules.agent.conversation import ConversationalAnswer, QueryResolver
from contextops.modules.agent.execution import KnowledgeWorker
from contextops.modules.agent.graph import PostgresAgentGraph
from contextops.modules.agent.reads import AgentReads
from contextops.modules.integrations.crypto import Cipher
from contextops.modules.integrations.google import Google
from contextops.modules.integrations.grants import GrantIssuer
from contextops.modules.integrations.mcp_client import MailClient
from contextops.modules.integrations.tokens import TokenProvider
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


async def open_mail(
    settings: InteractiveSettings, uow: UnitOfWork, resources: AsyncExitStack
) -> MailClient | None:
    if not settings.mcp_signing_key_path:
        return None
    if settings.environment == "production" or not (
        settings.mcp_discovery_token
        and settings.gmail_client_id
        and settings.gmail_client_secret
        and settings.gmail_master_key
        and settings.gmail_redirect_uri
    ):
        raise ValueError("Local MCP worker configuration incomplete or unavailable")
    http = await resources.enter_async_context(httpx.AsyncClient(trust_env=False))
    pool = await resources.enter_async_context(
        httpx.AsyncHTTPTransport(trust_env=False)
    )
    cache = Redis(
        host=settings.valkey_host,
        port=settings.valkey_port,
        socket_connect_timeout=2,
        socket_timeout=2,
    )
    resources.push_async_callback(cache.aclose)
    google = Google(
        settings.gmail_client_id,
        settings.gmail_client_secret.get_secret_value(),
        settings.gmail_redirect_uri,
        http,
    )
    tokens = TokenProvider(
        uow, Cipher(settings.gmail_master_key.get_secret_value()), google, cache
    )
    issuer = GrantIssuer.from_pem(uow, settings.mcp_signing_key_path.read_bytes())
    return MailClient(pool, settings.mcp_discovery_token, issuer, tokens)


async def build(
    settings: InteractiveSettings, resources: AsyncExitStack
) -> KnowledgeWorker:
    engine = create_database_engine(settings)
    resources.push_async_callback(engine.dispose)
    uow = UnitOfWork(create_session_factory(engine))
    search = await open_knowledge_search(settings, uow, resources)
    provider = await resources.enter_async_context(open_llm(LLMSettings()))
    builder = PromptBuilder()
    validator = PostgresEvidenceRevalidator(uow)
    graph = None
    if settings.checkpoint_password:
        dsn = make_conninfo(
            host=settings.postgres_host,
            port=settings.postgres_port,
            dbname=settings.postgres_db,
            password=settings.checkpoint_password.get_secret_value(),
        )
        graph = PostgresAgentGraph(
            uow,
            provider,
            dsn,
            AgentReads(search, validator, await open_mail(settings, uow, resources)),
        )
    return KnowledgeWorker(
        uow,
        ConversationalAnswer(
            uow,
            token_bytes(32),
            QueryResolver(provider, search, builder),
            AnswerQuestion(search, builder, provider, validator),
        ),
        graph,
    )


async def maintain(
    settings: InteractiveSettings,
    worker: KnowledgeWorker | ActionWorker,
    ready: asyncio.Event,
    key: str = KNOWLEDGE_READY,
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
                    await broker.set(key, token, ex=15)
            except (SQLAlchemyError, RedisError):
                log.warning("worker_readiness_unavailable")
            await asyncio.sleep(5)

    try:
        async with asyncio.TaskGroup() as group:
            group.create_task(advertise())
            while True:
                try:
                    await worker.recover()
                except SQLAlchemyError:
                    log.warning("worker_recovery_unavailable")
                await asyncio.sleep(30)
    finally:
        try:
            await broker.eval(
                "if redis.call('GET',KEYS[1]) == ARGV[1] then return redis.call('DEL',KEYS[1]) end return 0",
                1,
                key,
                token,
            )
        except RedisError:
            pass
        await broker.aclose()


def register(
    app: Celery,
    worker: KnowledgeWorker | ActionWorker,
    loop: asyncio.AbstractEventLoop,
    task_name: str = KNOWLEDGE_TASK,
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
            log.error("worker_task_interrupted", job_id=str(reference.job_id))

    app.task(execute, name=task_name, lazy=False, shared=False)


async def build_actions(
    settings: InteractiveSettings, resources: AsyncExitStack
) -> ActionWorker:
    engine = create_database_engine(settings)
    resources.push_async_callback(engine.dispose)
    uow = UnitOfWork(create_session_factory(engine))
    mail = await open_mail(settings, uow, resources)
    if not mail:
        raise ValueError("Action worker requires private Gmail MCP")
    return ActionWorker(
        uow, writer=GmailWriter(mail.issuer, mail.tokens, mail.pool, mail.discovery)
    )


def main(*, actions: bool = False) -> None:
    settings = InteractiveSettings.model_validate({})
    if not (settings.actions_enabled if actions else settings.interactive_enabled):
        return
    with asyncio.Runner() as runner, create_celery_app(settings) as app:
        resources = AsyncExitStack()
        try:
            worker = (
                runner.run(build_actions(settings, resources))
                if actions
                else runner.run(build(settings, resources))
            )
            loop = runner.get_loop()
            ready = asyncio.Event()

            def started(**kwargs: object) -> None:
                loop.call_soon_threadsafe(ready.set)

            register(app, worker, loop, ACTION_TASK if actions else KNOWLEDGE_TASK)
            worker_ready.connect(started, weak=False)
            pending = [
                loop.create_task(
                    maintain(
                        settings,
                        worker,
                        ready,
                        ACTION_READY if actions else KNOWLEDGE_READY,
                    )
                )
            ]
            if (
                isinstance(worker, KnowledgeWorker)
                and worker.graph
                and settings.actions_enabled
            ):
                resume = ActionWorker(worker.uow, graph=worker.graph)
                register(app, resume, loop, RESUME_TASK)
                pending.append(
                    loop.create_task(maintain(settings, resume, ready, RESUME_READY))
                )
            thread = Thread(target=loop.run_forever)
            thread.start()
            try:
                app.worker_main(
                    [
                        "worker",
                        "--pool=solo",
                        "--concurrency=1",
                        "--queues=actions" if actions else "--queues=interactive",
                        "--without-gossip",
                        "--without-mingle",
                        f"--loglevel={settings.log_level}",
                    ]
                )
            finally:
                worker_ready.disconnect(started)
                loop.call_soon_threadsafe(loop.stop)
                thread.join()
                for task in pending:
                    task.cancel()

                async def drain() -> None:
                    await asyncio.gather(*pending, return_exceptions=True)

                runner.run(drain())
        finally:
            runner.run(resources.aclose())


if __name__ == "__main__":
    main()
