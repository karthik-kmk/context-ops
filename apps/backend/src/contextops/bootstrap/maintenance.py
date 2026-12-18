"""Periodic maintenance. Each database call commits before any filesystem I/O."""

import asyncio
import os
from collections.abc import Iterator
from itertools import islice
from pathlib import Path

import psycopg
import structlog

from contextops.modules.documents.local_storage import LocalDocumentStorage
from contextops.modules.documents.storage import DocumentStorage, StorageError

log = structlog.get_logger(__name__)


def connect() -> psycopg.Connection[tuple[object, ...]]:
    return psycopg.connect(
        host=os.environ["POSTGRES_HOST"],
        port=os.getenv("POSTGRES_PORT", "5432"),
        dbname=os.getenv("POSTGRES_DB", "contextops"),
        user="contextops_maintenance",
        password=os.environ["CONTEXTOPS_MAINTENANCE_PASSWORD"],
        autocommit=True,
        connect_timeout=5,
        options="-c statement_timeout=15000 -c lock_timeout=2000",
    )


async def run_batch(storage: DocumentStorage, scan: Iterator[str | None]) -> int:
    completed = 0
    with connect() as db:
        db.execute("SELECT infra.retain_batch()")
        db.execute("SELECT infra.prepare_cleanup()")
        for _ in range(20):
            row = db.execute("SELECT * FROM infra.claim_source()").fetchone()
            if not row:
                break
            key, token = row
            try:
                await storage.delete(str(key))
            except StorageError:
                log.warning("source_cleanup_failed")
                success = False
            else:
                completed += 1
                success = True
            db.execute("SELECT infra.finish_source(%s,%s)", (token, success))
        db.execute("SELECT infra.prepare_cleanup()")
        for candidate in islice(scan, 200):
            if candidate == "":
                break
            if candidate:
                db.execute("SELECT infra.retire_orphan(%s)", (candidate,))
    return completed


def scans(storage: LocalDocumentStorage) -> Iterator[str | None]:
    while True:
        yield from storage.scan_sources()
        yield ""  # End this batch even for an empty directory.


async def main() -> None:
    storage = LocalDocumentStorage(Path(os.environ["DOCUMENT_STORAGE_ROOT"]))
    scan = scans(storage)
    while True:
        try:
            removed = await run_batch(storage, scan)
            log.info("maintenance_completed", removed=removed)
        except (psycopg.Error, StorageError, OSError):
            log.warning("maintenance_unavailable")
            scan = scans(storage)
        await asyncio.sleep(60)


if __name__ == "__main__":
    asyncio.run(main())
