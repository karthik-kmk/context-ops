import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from typing import Literal

from psycopg import AsyncConnection
from pydantic import BaseModel
from redis.asyncio import Redis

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
    settings: Settings, postgres_probe: Probe | None, valkey_probe: Probe | None
) -> AsyncIterator[ReadinessProbes]:
    async def select_one() -> bool:
        password = settings.postgres_password
        if password is None:
            return False
        connection = await AsyncConnection.connect(
            host=settings.postgres_host,
            port=settings.postgres_port,
            dbname=settings.postgres_db,
            user=settings.postgres_user,
            password=password.get_secret_value(),
            autocommit=True,
        )
        async with connection:
            cursor = await connection.execute("SELECT 1")
            return await cursor.fetchone() == (1,)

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
