from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import TypedDict

from fastapi import FastAPI, Request, Response

from contextops.bootstrap.health import (
    Liveness,
    Probe,
    Readiness,
    ReadinessProbes,
    open_readiness_probes,
)
from contextops.shared.config import Settings
from contextops.shared.database import (
    UnitOfWork,
    create_database_engine,
    create_session_factory,
)
from contextops.shared.observability.request_logging import RequestLoggingMiddleware


class LifespanState(TypedDict):
    readiness_probes: ReadinessProbes
    unit_of_work: UnitOfWork | None


def create_app(
    settings: Settings | None = None,
    *,
    postgres_probe: Probe | None = None,
    valkey_probe: Probe | None = None,
) -> FastAPI:
    settings = Settings() if settings is None else settings

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[LifespanState]:
        async with AsyncExitStack() as resources:
            engine = None
            unit_of_work = None
            if settings.postgres_password is not None:
                engine = create_database_engine(settings)
                resources.push_async_callback(engine.dispose)
                unit_of_work = UnitOfWork(create_session_factory(engine))
            probes = await resources.enter_async_context(
                open_readiness_probes(settings, engine, postgres_probe, valkey_probe)
            )
            yield {"readiness_probes": probes, "unit_of_work": unit_of_work}

    app = FastAPI(title="ContextOps API", version="0.1.0", lifespan=lifespan)
    app.add_middleware(RequestLoggingMiddleware, log_level=settings.log_level)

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
