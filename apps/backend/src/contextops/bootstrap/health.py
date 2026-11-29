import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from contextops.shared.config import Settings

Probe = Callable[[], Awaitable[bool]]
DependencyStatus = Literal["up", "down"]


class Liveness(BaseModel):
    status: Literal["ok"] = "ok"


class DependencyHealth(BaseModel):
    postgres: DependencyStatus
    valkey: DependencyStatus


class Readiness(BaseModel):
    status: Literal["ready", "not_ready"]
    dependencies: DependencyHealth


@dataclass(frozen=True)
class ReadinessProbes:
    postgres: Probe
    valkey: Probe
    timeout: float

    async def check(self) -> Readiness:
        postgres, valkey = await asyncio.gather(
            self._check(self.postgres),
            self._check(self.valkey),
        )
        return Readiness(
            status="ready" if postgres == valkey == "up" else "not_ready",
            dependencies=DependencyHealth(postgres=postgres, valkey=valkey),
        )

    async def _check(self, probe: Probe) -> DependencyStatus:
        try:
            async with asyncio.timeout(self.timeout):
                return "up" if await probe() else "down"
        except Exception:
            # Connection errors can include credentials or connection details.
            return "down"


@asynccontextmanager
async def open_readiness_probes(
    settings: Settings,
    engine: AsyncEngine | None,
    postgres_probe: Probe | None,
    valkey_probe: Probe | None,
) -> AsyncIterator[ReadinessProbes]:
    async def select_one() -> bool:
        if engine is None:
            return False
        async with engine.connect() as connection:
            return bool(await connection.scalar(text("SELECT 1")) == 1)

    async with AsyncExitStack() as resources:
        valkey = None
        if valkey_probe is None and settings.valkey_host is not None:
            valkey = Redis(
                host=settings.valkey_host, port=settings.valkey_port, protocol=2
            )
            resources.push_async_callback(valkey.aclose)

        async def ping() -> bool:
            return valkey is not None and bool(await valkey.ping())

        yield ReadinessProbes(
            postgres=postgres_probe if postgres_probe is not None else select_one,
            valkey=valkey_probe if valkey_probe is not None else ping,
            timeout=settings.readiness_timeout_seconds,
        )
