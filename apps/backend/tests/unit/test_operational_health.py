import asyncio
import json
import re

import pytest
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from structlog.contextvars import get_contextvars

from contextops.bootstrap.api import create_app
from contextops.shared.config import Settings


async def up() -> bool:
    return True


async def down() -> bool:
    raise RuntimeError("postgresql://private-user:private-password@private-host")


def test_liveness_skips_both_probes() -> None:
    checked = False

    async def record_call() -> bool:
        nonlocal checked
        checked = True
        return True

    app = create_app(
        Settings(_env_file=None), postgres_probe=record_call, valkey_probe=record_call
    )
    with TestClient(app) as client:
        response = client.get("/health/live")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert not checked


@pytest.mark.parametrize(
    ("postgres_ok", "valkey_ok"),
    [(True, True), (True, False), (False, True), (False, False)],
)
def test_readiness_reports_each_dependency(
    postgres_ok: bool, valkey_ok: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    app = create_app(
        Settings(_env_file=None),
        postgres_probe=up if postgres_ok else down,
        valkey_probe=up if valkey_ok else down,
    )
    with TestClient(app) as client:
        response = client.get("/health/ready")

    healthy = postgres_ok and valkey_ok
    assert response.status_code == (200 if healthy else 503)
    assert response.json() == {
        "status": "ready" if healthy else "not_ready",
        "dependencies": {
            "postgres": "up" if postgres_ok else "down",
            "valkey": "up" if valkey_ok else "down",
        },
    }
    assert "private-password" not in capsys.readouterr().out


def test_readiness_times_out_and_cancels_a_stalled_probe() -> None:
    cancelled = False

    async def stalls() -> bool:
        nonlocal cancelled
        try:
            await asyncio.sleep(10)
            return True
        finally:
            cancelled = True

    app = create_app(
        Settings(_env_file=None, readiness_timeout_seconds=0.05),
        postgres_probe=stalls,
        valkey_probe=up,
    )
    with TestClient(app) as client:
        response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["dependencies"] == {"postgres": "down", "valkey": "up"}
    assert cancelled


@pytest.mark.parametrize(
    "headers",
    [
        [],
        [("X-Request-ID", "unsafe value")],
        [("X-Request-ID", "a" * 65)],
        [("X-Request-ID", "one"), ("X-Request-ID", "two")],
    ],
)
def test_missing_or_invalid_request_id_is_replaced(
    headers: list[tuple[str, str]],
) -> None:
    with TestClient(create_app(Settings(_env_file=None))) as client:
        response = client.get("/health/live", headers=headers)
    assert re.fullmatch(r"[0-9a-f]{32}", response.headers["X-Request-ID"])


def test_request_logging_propagates_id_and_omits_untrusted_data(
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = create_app(Settings(_env_file=None))

    @app.get("/sample/{parameter}")
    async def sample(parameter: str) -> None:
        raise RuntimeError("private-error")

    with TestClient(app) as client:
        response = client.get(
            "/sample/private-path?query=private-query",
            headers={"X-Request-ID": "manual-check-001", "Cookie": "private-cookie"},
        )

    assert response.status_code == 500
    assert response.headers["X-Request-ID"] == "manual-check-001"
    assert response.json() == {"detail": "Internal Server Error"}
    output = capsys.readouterr().out
    assert "private-" not in output
    records = [json.loads(line) for line in output.splitlines()]
    assert len(records) == 1
    record = records[0]
    assert record["request_id"] == "manual-check-001"
    assert record["route"] == "/sample/{parameter}"
    assert record["method"] == "GET"
    assert record["status"] == 500
    assert record["event"] == "request_failed"
    assert record["level"] == "error"
    assert record["timestamp"]
    assert record["duration_ms"] >= 0


def test_concurrent_requests_isolate_and_clear_context(
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def exercise() -> None:
        app = create_app(Settings(_env_file=None))
        entered = 0
        both_entered = asyncio.Event()

        @app.get("/check")
        async def check() -> dict[str, str]:
            nonlocal entered
            entered += 1
            if entered == 2:
                both_entered.set()
            await asyncio.wait_for(both_entered.wait(), timeout=2)
            return {"request_id": get_contextvars()["request_id"]}

        async with AsyncClient(
            transport=ASGITransport(app), base_url="http://test"
        ) as client:

            async def request(request_id: str) -> None:
                response = await client.get(
                    "/check", headers={"X-Request-ID": request_id}
                )
                assert response.headers["X-Request-ID"] == request_id
                assert response.json() == {"request_id": request_id}
                assert "request_id" not in get_contextvars()

            await asyncio.gather(request("first"), request("second"))

    asyncio.run(exercise())
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert {record["request_id"] for record in records} == {"first", "second"}
    assert len(records) == 2


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("CONTEXTOPS_ENV", "unknown"),
        ("LOG_LEVEL", "VERBOSE"),
        ("POSTGRES_PORT", "65536"),
        ("POSTGRES_HOST", "postgresql://user:private-password@host"),
        ("POSTGRES_DB", "invalid name"),
        ("POSTGRES_USER", "contextops_admin"),
        ("POSTGRES_POOL_SIZE", "0"),
        ("POSTGRES_MAX_OVERFLOW", "-1"),
        ("VALKEY_HOST", "redis://valkey"),
        ("VALKEY_PORT", "0"),
        ("READINESS_TIMEOUT_SECONDS", "0"),
        ("READINESS_TIMEOUT_SECONDS", "6"),
    ],
)
def test_settings_validate_environment_values(
    monkeypatch: pytest.MonkeyPatch, variable: str, value: str
) -> None:
    monkeypatch.setenv(variable, value)
    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None)
    assert "private-password" not in str(error.value)


def test_settings_mask_postgres_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONTEXTOPS_APP_PASSWORD", "private-password")
    monkeypatch.setenv("POSTGRES_PORT", "5433")
    settings = Settings(_env_file=None)
    assert settings.postgres_port == 5433
    assert settings.postgres_password is not None
    assert "private-password" not in repr(settings)
    assert "private-password" not in settings.model_dump_json()


def test_backend_ignores_bootstrap_postgres_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CONTEXTOPS_APP_PASSWORD", raising=False)
    monkeypatch.setenv("POSTGRES_PASSWORD", "bootstrap-secret")

    settings = Settings(_env_file=None)
    assert settings.postgres_user == "contextops_app"
    assert settings.postgres_password is None
