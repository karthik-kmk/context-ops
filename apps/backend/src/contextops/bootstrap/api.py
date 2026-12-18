from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import TypedDict

import httpx
from anyio import to_thread
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis

from contextops.bootstrap.health import (
    Liveness,
    Probe,
    Readiness,
    ReadinessProbes,
    open_readiness_probes,
)
from contextops.bootstrap.llm import LazyLLM, LLMSettings
from contextops.bootstrap.retrieval import open_knowledge_search
from contextops.modules.actions.api import ActionHttp
from contextops.modules.actions.api import router as action_router
from contextops.modules.agent.api import ChatHttp
from contextops.modules.agent.api import router as chat_router
from contextops.modules.agent.execution_api import router as execution_router
from contextops.modules.agent.submission import SubmitMessage
from contextops.modules.documents.lifecycle import DocumentLifecycle
from contextops.modules.documents.lifecycle_api import DocumentHttp
from contextops.modules.documents.lifecycle_api import (
    router as document_lifecycle_router,
)
from contextops.modules.documents.local_storage import LocalDocumentStorage
from contextops.modules.documents.storage import DocumentStorage
from contextops.modules.documents.upload import UploadDocument
from contextops.modules.documents.upload_api import DocumentUploadHttp
from contextops.modules.documents.upload_api import router as document_router
from contextops.modules.documents.upload_postgres import PostgresUploadStore
from contextops.modules.identity.auth import Authentication, AuthError
from contextops.modules.identity.auth_api import AuthHttp, problem
from contextops.modules.identity.auth_api import router as auth_router
from contextops.modules.identity.auth_postgres import PostgresAuthStore
from contextops.modules.identity.auth_security import (
    CsrfTokens,
    ValkeyEmployeeLimiter,
    ValkeyLoginLimiter,
    ValkeyUserLimiter,
)
from contextops.modules.identity.employee_cursor import EmployeeCursor
from contextops.modules.identity.employees import EmployeeManagement
from contextops.modules.identity.employees_api import EmployeeHttp
from contextops.modules.identity.employees_api import router as employee_router
from contextops.modules.identity.employees_postgres import PostgresEmployeeStore
from contextops.modules.identity.password_hashing import Argon2idPasswordHasher
from contextops.modules.integrations.api import Gmail
from contextops.modules.integrations.api import router as gmail_router
from contextops.modules.integrations.grants import GrantIssuer
from contextops.modules.integrations.mail_api import router as mail_router
from contextops.modules.integrations.mcp_client import MailClient
from contextops.modules.retrieval.answer import AnswerQuestion
from contextops.modules.retrieval.ask_api import AskHttp
from contextops.modules.retrieval.ask_api import router as ask_router
from contextops.modules.retrieval.postgres import PostgresEvidenceRevalidator
from contextops.modules.retrieval.prompt import PromptBuilder
from contextops.modules.retrieval.search_api import SearchHttp
from contextops.modules.retrieval.search_api import router as search_router
from contextops.shared.config import Settings
from contextops.shared.database import (
    UnitOfWork,
    create_database_engine,
    create_session_factory,
)
from contextops.shared.observability.request_logging import RequestLoggingMiddleware


class LifespanState(TypedDict):
    gmail: Gmail | None
    readiness_probes: ReadinessProbes
    unit_of_work: UnitOfWork | None
    auth_http: AuthHttp | None
    employee_http: EmployeeHttp | None
    document_storage: DocumentStorage | None
    document_upload_http: DocumentUploadHttp | None
    document_http: DocumentHttp | None
    search_http: SearchHttp | None
    action_http: ActionHttp | None
    chat_http: ChatHttp | None
    ask_http: AskHttp | None


def create_app(
    settings: Settings | None = None,
    *,
    postgres_probe: Probe | None = None,
    valkey_probe: Probe | None = None,
    gmail_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    settings = Settings() if settings is None else settings

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[LifespanState]:
        async with AsyncExitStack() as resources:
            storage_root = settings.document_storage_root
            document_storage = (
                LocalDocumentStorage(storage_root) if storage_root is not None else None
            )
            engine = None
            unit_of_work = None
            if settings.postgres_password is not None:
                engine = create_database_engine(settings)
                resources.push_async_callback(engine.dispose)
                unit_of_work = UnitOfWork(create_session_factory(engine))
            probes = await resources.enter_async_context(
                open_readiness_probes(settings, engine, postgres_probe, valkey_probe)
            )
            auth_http = None
            employee_http = None
            document_upload_http = None
            document_http = None
            search_http = None
            action_http = None
            chat_http = None
            ask_http = None
            slug, secret = settings.auth_tenant_slug, settings.auth_csrf_secret
            if unit_of_work is not None and slug is not None and secret is not None:
                valkey = None
                if settings.valkey_host is not None:
                    valkey = Redis(
                        host=settings.valkey_host,
                        port=settings.valkey_port,
                        protocol=2,
                        socket_connect_timeout=1.0,
                        socket_timeout=1.0,
                    )
                    resources.push_async_callback(valkey.aclose)
                key = secret.get_secret_value().encode()
                llm = LLMSettings()
                action_http = ActionHttp(
                    unit_of_work,
                    key,
                    ValkeyEmployeeLimiter(valkey, key),
                    ValkeyUserLimiter(
                        valkey,
                        key,
                        namespace="approval",
                        limit=10,
                        unavailable_code="ACTIONS_UNAVAILABLE",
                        unavailable_detail="Actions are temporarily unavailable.",
                    ),
                )
                chat_http = ChatHttp(
                    unit_of_work,
                    key,
                    ValkeyEmployeeLimiter(valkey, key),
                    ValkeyUserLimiter(
                        valkey,
                        key,
                        namespace="chat",
                        limit=10,
                        unavailable_code="CHAT_UNAVAILABLE",
                        unavailable_detail="Chat is temporarily unavailable.",
                    ),
                    SubmitMessage(unit_of_work, key, llm.llm_provider, llm.llm_model),
                    valkey,
                )
                document_http = DocumentHttp(
                    unit_of_work, key, DocumentLifecycle(unit_of_work, document_storage)
                )
                hasher = Argon2idPasswordHasher()
                dummy_hash = await to_thread.run_sync(
                    hasher.hash, "contextops-dummy-verification-password"
                )
                auth_http = AuthHttp(
                    Authentication(
                        PostgresAuthStore(unit_of_work, slug),
                        hasher,
                        ValkeyLoginLimiter(valkey, key, slug),
                        dummy_hash,
                    ),
                    CsrfTokens(key),
                    frozenset(settings.auth_allowed_origins),
                    not settings.auth_allow_insecure_cookie,
                )
                employee_http = EmployeeHttp(
                    EmployeeManagement(PostgresEmployeeStore(unit_of_work), hasher),
                    EmployeeCursor(key),
                    ValkeyEmployeeLimiter(valkey, key),
                )
                if settings.retrieval_enabled:
                    search_http = SearchHttp(
                        await open_knowledge_search(settings, unit_of_work, resources),
                        ValkeyUserLimiter(
                            valkey,
                            key,
                            namespace="knowledge-search",
                            limit=30,
                            unavailable_code="RETRIEVAL_UNAVAILABLE",
                            unavailable_detail="Knowledge retrieval is temporarily unavailable.",
                        ),
                    )
                    ask_http = AskHttp(
                        AnswerQuestion(
                            search_http.service,
                            PromptBuilder(),
                            LazyLLM(resources),
                            PostgresEvidenceRevalidator(unit_of_work),
                        ),
                        ValkeyUserLimiter(
                            valkey,
                            key,
                            namespace="employee",
                            limit=120,
                            unavailable_code="RETRIEVAL_UNAVAILABLE",
                            unavailable_detail="Knowledge retrieval is temporarily unavailable.",
                        ),
                        ValkeyUserLimiter(
                            valkey,
                            key,
                            namespace="knowledge-ask",
                            limit=10,
                            unavailable_code="RETRIEVAL_UNAVAILABLE",
                            unavailable_detail="Knowledge retrieval is temporarily unavailable.",
                        ),
                    )
                if document_storage is not None:
                    document_upload_http = DocumentUploadHttp(
                        UploadDocument(
                            document_storage, PostgresUploadStore(unit_of_work)
                        ),
                        ValkeyUserLimiter(
                            valkey,
                            key,
                            namespace="document-upload",
                            limit=10,
                            unavailable_code="UPLOAD_UNAVAILABLE",
                            unavailable_detail="Document upload is temporarily unavailable.",
                        ),
                    )
            gmail = None
            if unit_of_work and settings.gmail_client_id and auth_http and secret:
                client = await resources.enter_async_context(
                    httpx.AsyncClient(transport=gmail_transport, trust_env=False)
                )
                gmail = Gmail(
                    settings,
                    unit_of_work,
                    client,
                    valkey,
                    secret.get_secret_value().encode(),
                )
                if settings.mcp_signing_key_path:
                    if (
                        settings.environment == "production"
                        or not settings.mcp_discovery_token
                    ):
                        raise ValueError(
                            "Local Gmail MCP requires private discovery configuration"
                        )
                    pool = await resources.enter_async_context(
                        httpx.AsyncHTTPTransport(trust_env=False)
                    )
                    issuer = GrantIssuer.from_pem(
                        unit_of_work, settings.mcp_signing_key_path.read_bytes()
                    )
                    gmail.agent_mail = MailClient(
                        pool, settings.mcp_discovery_token, issuer, gmail.tokens
                    )
            yield {
                "gmail": gmail,
                "readiness_probes": probes,
                "unit_of_work": unit_of_work,
                "auth_http": auth_http,
                "employee_http": employee_http,
                "document_storage": document_storage,
                "document_upload_http": document_upload_http,
                "document_http": document_http,
                "search_http": search_http,
                "action_http": action_http,
                "chat_http": chat_http,
                "ask_http": ask_http,
            }

    app = FastAPI(title="ContextOps API", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.auth_allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=[
            "Content-Type",
            "X-CSRF-Token",
            "X-Request-ID",
            "Idempotency-Key",
            "Last-Event-ID",
        ],
        expose_headers=["X-Request-ID", "Location"],
    )
    app.add_middleware(RequestLoggingMiddleware, log_level=settings.log_level)
    app.include_router(auth_router)
    app.include_router(gmail_router)
    app.include_router(mail_router)
    app.include_router(action_router)
    app.include_router(employee_router)
    app.include_router(document_router)
    app.include_router(document_lifecycle_router)
    app.include_router(search_router)
    app.include_router(chat_router)
    app.include_router(execution_router)
    app.include_router(ask_router)

    @app.exception_handler(AuthError)
    async def auth_error(_: Request, error: AuthError) -> Response:
        return problem(error)

    @app.get("/health/live", tags=["health"])
    async def live() -> Liveness:
        return Liveness()

    @app.get("/health/ready", tags=["health"], responses={503: {"model": Readiness}})
    async def ready(request: Request, response: Response) -> Readiness:
        probes: ReadinessProbes = request.state.readiness_probes
        result = await probes.check()
        if result.status == "not_ready":
            response.status_code = 503
        return result

    return app
