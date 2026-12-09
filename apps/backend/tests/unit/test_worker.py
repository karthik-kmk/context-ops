import asyncio
import json
from pathlib import Path
from uuid import uuid4

import pytest
from kombu.serialization import dumps, loads
from pydantic import ValidationError

from contextops.bootstrap import worker
from contextops.shared.config import WorkerSettings


@pytest.fixture
def worker_settings(monkeypatch, tmp_path: Path) -> WorkerSettings:
    monkeypatch.setenv("POSTGRES_USER", "contextops_worker")
    monkeypatch.setenv("CONTEXTOPS_WORKER_PASSWORD", "synthetic-worker")
    monkeypatch.setenv("VALKEY_HOST", "valkey")
    monkeypatch.setenv("VALKEY_PORT", "6379")
    monkeypatch.setenv("DOCUMENT_STORAGE_ROOT", str(tmp_path))
    monkeypatch.delenv("POSTGRES_POOL_SIZE", raising=False)
    monkeypatch.delenv("POSTGRES_MAX_OVERFLOW", raising=False)
    return WorkerSettings(_env_file=None)


def test_worker_settings(worker_settings):
    assert worker_settings.postgres_user == "contextops_worker"
    assert worker_settings.postgres_pool_size == 2
    assert worker_settings.postgres_max_overflow == 1
    assert "synthetic-worker" not in repr(worker_settings)
    engine = worker.create_database_engine(worker_settings)
    try:
        assert engine.url.username == "contextops_worker"
        assert engine.pool.size() == 2
    finally:
        asyncio.run(engine.dispose())


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("POSTGRES_USER", "contextops_migrator"),
        ("CONTEXTOPS_WORKER_PASSWORD", ""),
        ("VALKEY_HOST", "redis://valkey"),
        ("VALKEY_PORT", "0"),
        ("POSTGRES_POOL_SIZE", "0"),
        ("DOCUMENT_STORAGE_ROOT", "relative/path"),
    ],
)
def test_worker_rejects_invalid_settings(worker_settings, monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    monkeypatch.setenv("CONTEXTOPS_MIGRATOR_PASSWORD", "synthetic-migrator")
    monkeypatch.setenv("CONTEXTOPS_APP_PASSWORD", "synthetic-app")
    with pytest.raises(ValidationError):
        WorkerSettings(_env_file=None)


def test_celery_delivery_and_routes(worker_settings):
    app = worker.create_celery_app(worker_settings)
    assert app.conf.broker_url == "redis://valkey:6379/1"
    assert app.conf.accept_content == ["json"]
    assert app.conf.task_serializer == "json"
    assert app.conf.task_acks_late is True
    assert app.conf.task_reject_on_worker_lost is True
    assert app.conf.worker_prefetch_multiplier == 1
    assert app.conf.task_ignore_result is True
    assert app.conf.result_backend is None
    assert app.conf.broker_connection_retry_on_startup is True
    assert app.conf.broker_transport_options == {"visibility_timeout": 3600}
    assert app.conf.worker_enable_remote_control is False
    assert app.conf.task_create_missing_queues is False
    assert set(app.amqp.queues) == {
        "ingestion",
        "interactive",
        "actions",
        "maintenance",
    }
    for queue in app.amqp.queues:
        route = app.amqp.router.route({}, f"contextops.{queue}.example")
        assert route["queue"].name == queue
        assert route["queue"].routing_key == queue
    assert not any(name.startswith("contextops.") for name in app.tasks)


def test_job_reference_serialization():
    job_id = str(uuid4())
    payload = {"schema_version": 1, "job_id": job_id}
    reference = worker.JobReference.model_validate(payload)
    content_type, encoding, body = dumps(reference.model_dump(mode="json"), "json")
    assert content_type == "application/json"
    assert json.loads(body) == payload
    assert (
        worker.JobReference.model_validate(
            loads(body, content_type, encoding, accept={"application/json"})
        )
        == reference
    )
    for invalid in (
        {**payload, "content": "unexpected"},
        {**payload, "job_id": "invalid"},
        {**payload, "schema_version": 2},
        {**payload, "schema_version": True},
        {"job_id": job_id},
    ):
        with pytest.raises(ValidationError):
            worker.JobReference.model_validate(invalid)


def test_runtime_reuses_one_loop_and_disposes_on_it(worker_settings, monkeypatch):
    lifecycle = []

    class Engine:
        async def dispose(self):
            lifecycle.append(("dispose", asyncio.get_running_loop()))

    def open_engine(settings):
        assert settings is worker_settings
        lifecycle.append(("open", asyncio.get_running_loop()))
        return Engine()

    async def current_loop():
        return asyncio.get_running_loop()

    monkeypatch.setattr(worker, "create_database_engine", open_engine)
    monkeypatch.setattr(worker, "create_session_factory", lambda engine: object())
    runtime = worker.WorkerRuntime(worker_settings)
    assert lifecycle == []
    with pytest.raises(RuntimeError, match="not initialized"):
        runtime.run(current_loop())
    runtime.start()
    try:
        with pytest.raises(RuntimeError, match="already initialized"):
            runtime.start()
        loop = runtime.run(current_loop())
        assert runtime.run(current_loop()) is loop
        assert runtime.unit_of_work is runtime.unit_of_work
    finally:
        runtime.close()
    assert lifecycle == [("open", loop), ("dispose", loop)]
    assert loop.is_closed()
    runtime.close()
    with pytest.raises(RuntimeError, match="not initialized"):
        _ = runtime.unit_of_work
