from asyncio import Event, get_running_loop, wait_for
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from random import uniform
from typing import Protocol
from uuid import UUID

import structlog

POLL_SECONDS = 0.25
HEARTBEAT_SECONDS = 15
RECOVERY_SECONDS = 30
LOST_SCAN_SECONDS = 60
logger = structlog.get_logger(__name__)


def retry_delay(attempt: int) -> float:
    exponent = min(max(0, attempt - 1), 6)
    return uniform(0.5, 1.0) * min(300, 5 * (1 << exponent))


@dataclass(frozen=True, slots=True)
class Publication:
    event_id: UUID
    job_id: UUID
    token: UUID
    job_attempt: int
    publication_attempt: int
    correlation_id: UUID


class Outbox(Protocol):
    async def claim(self, *, include_lost: bool = False) -> list[Publication]: ...
    async def acknowledge(self, claim: Publication) -> bool: ...
    async def defer(self, claim: Publication, delay: float) -> bool: ...


class PublishFailed(Exception):
    """The broker did not confirm publication."""


class Publisher(Protocol):
    async def publish(self, job_id: UUID) -> None: ...


class Dispatcher:
    def __init__(self, outbox: Outbox, publisher: Publisher) -> None:
        self._outbox = outbox
        self._publisher = publisher

    async def dispatch_batch(self, stop: Event, *, include_lost: bool = False) -> None:
        for claim in await self._outbox.claim(include_lost=include_lost):
            if stop.is_set():
                # Unpublished claims in this batch become eligible on lease expiry.
                return
            log = logger.bind(
                correlation_id=str(claim.correlation_id), job_id=str(claim.job_id)
            )
            try:
                await self._publisher.publish(claim.job_id)
            except PublishFailed:
                await self._outbox.defer(claim, retry_delay(claim.publication_attempt))
                log.warning("ingestion_publication_deferred")
            else:
                if await self._outbox.acknowledge(claim):
                    log.info("ingestion_publication_acknowledged")
                else:
                    log.warning("ingestion_publication_fence_lost")

    async def run(
        self, stop: Event, *, ready: Callable[[], Awaitable[bool]] | None = None
    ) -> None:
        loop = get_running_loop()
        next_lost_scan = loop.time()
        while not stop.is_set():
            include_lost = loop.time() >= next_lost_scan
            if ready is None or await ready():
                await self.dispatch_batch(stop, include_lost=include_lost)
                if include_lost:
                    next_lost_scan = loop.time() + LOST_SCAN_SECONDS
            try:
                await wait_for(stop.wait(), timeout=POLL_SECONDS)
            except TimeoutError:
                pass


@dataclass(frozen=True, slots=True)
class IngestionClaim:
    job_id: UUID
    version_id: UUID
    generation: int
    attempt: int
    token: UUID
    correlation_id: UUID


class Failure(StrEnum):
    TRANSIENT = "INGESTION_TRANSIENT"
    PERMANENT = "INGESTION_PERMANENT"
    LEASE_EXPIRED = "INGESTION_LEASE_EXPIRED"


class IngestionJobs(Protocol):
    async def claim(self, job_id: UUID) -> IngestionClaim | None: ...
    async def heartbeat(self, claim: IngestionClaim) -> bool: ...
    async def complete(self, claim: IngestionClaim) -> bool: ...
    async def fail(
        self, claim: IngestionClaim, failure: Failure, *, code: StrEnum | None = None
    ) -> bool: ...
    async def expired(self, after: UUID | None) -> list[UUID]: ...
    async def recover(self, job_id: UUID) -> bool: ...


async def maintain_ingestion_lease(
    jobs: IngestionJobs, claim: IngestionClaim, stop: Event
) -> bool:
    """Return false when the caller must stop work because its fence was lost."""
    while not stop.is_set():
        try:
            await wait_for(stop.wait(), timeout=HEARTBEAT_SECONDS)
        except TimeoutError:
            if not await jobs.heartbeat(claim):
                return False
    return True


async def recover_ingestion(jobs: IngestionJobs, stop: Event) -> None:
    # Move past ineligible owners and wrap, so they cannot starve the scan.
    after: UUID | None = None
    while not stop.is_set():
        candidates = await jobs.expired(after)
        for job_id in candidates:
            if stop.is_set():
                return
            await jobs.recover(job_id)
        after = candidates[-1] if candidates else None
        try:
            await wait_for(stop.wait(), timeout=RECOVERY_SECONDS)
        except TimeoutError:
            pass
