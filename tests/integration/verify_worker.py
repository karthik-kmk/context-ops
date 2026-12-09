import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from sqlalchemy import text

from contextops.bootstrap.worker import (
    JobReference,
    WorkerRuntime,
    create_celery_app,
    run_ingestion_worker,
)
from contextops.shared.config import WorkerSettings

TASK_NAME = "contextops.ingestion.verification_probe"


def serve(settings: WorkerSettings) -> None:
    app = create_celery_app(settings)
    runtime = WorkerRuntime(settings)

    async def check_role() -> None:
        async with runtime.unit_of_work.unscoped() as session:
            row = (
                await session.execute(
                    text(
                        "SELECT current_user, rolsuper, rolbypassrls, "
                        "has_database_privilege(current_database(), 'CREATE') "
                        "FROM pg_roles WHERE rolname = current_user"
                    )
                )
            ).one()
            assert tuple(row) == ("contextops_worker", False, False, False)

    @app.task(name=TASK_NAME, lazy=False, shared=False)
    def probe(payload: dict[str, object]) -> None:
        JobReference.model_validate(payload)
        runtime.run(check_role())

    run_ingestion_worker(app, settings, runtime)


def wait_for_log(process: subprocess.Popen, log: Path, marker: str) -> str:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        output = log.read_text()
        if marker in output:
            return output
        if process.poll() is not None:
            break
        time.sleep(0.2)
    raise AssertionError(f"Worker did not log {marker!r}:\n{log.read_text()}")


def verify(settings: WorkerSettings) -> None:
    assert os.getuid() != 0
    assert settings.document_storage_root.is_dir()
    assert os.access(settings.document_storage_root, os.R_OK | os.W_OK | os.X_OK)
    assert {
        "POSTGRES_PASSWORD",
        "PGPASSWORD",
        "FLYWAY_PASSWORD",
        "CONTEXTOPS_APP_PASSWORD",
        "CONTEXTOPS_MIGRATOR_PASSWORD",
        "CONTEXTOPS_MAINTENANCE_PASSWORD",
    }.isdisjoint(os.environ)
    app = create_celery_app(settings)
    assert app.conf.result_backend is None
    reference = JobReference(schema_version=1, job_id=uuid4())
    with tempfile.TemporaryDirectory() as directory:
        log = Path(directory) / "worker.log"
        with log.open("w") as output:
            with subprocess.Popen(
                [sys.executable, __file__, "serve"],
                stdout=output,
                stderr=subprocess.STDOUT,
            ) as process:
                try:
                    startup = wait_for_log(process, log, " ready.")
                    assert "Connected to redis://" in startup
                    assert "concurrency: 1 (prefork)" in startup
                    assert "results: disabled://" in " ".join(startup.split())
                    assert "exchange=ingestion(direct) key=ingestion" in startup
                    assert not any(
                        f"key={queue}" in startup
                        for queue in ("interactive", "actions", "maintenance")
                    )
                    result = app.send_task(
                        TASK_NAME, args=[reference.model_dump(mode="json")]
                    )
                    succeeded = f"Task {TASK_NAME}[{result.id}] succeeded"
                    wait_for_log(process, log, succeeded)
                finally:
                    if process.poll() is None:
                        process.terminate()
                    try:
                        process.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                        raise
        logs = log.read_text()
        assert process.returncode == 0, logs
        assert "Warm shutdown" in logs, logs
        assert logs.count(succeeded) == 1, logs
    print("Synthetic ingestion probe succeeded once as contextops_worker")
    print("Worker shut down cleanly with results disabled")


if __name__ == "__main__":
    settings = WorkerSettings.model_validate({})
    if sys.argv[1:] == ["serve"]:
        serve(settings)
    else:
        verify(settings)
