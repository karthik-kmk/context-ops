from fastapi.testclient import TestClient

from contextops.bootstrap.api import create_app
from contextops.main import app


def test_openapi_reports_api_metadata() -> None:
    with TestClient(app) as client:
        response = client.get("/openapi.json")

    assert response.status_code == 200
    schema = response.json()
    assert {"/health/live", "/health/ready"} <= schema["paths"].keys()
    info = schema["info"]
    assert info["title"] == "ContextOps API"
    assert info["version"] == "0.1.0"


def test_unknown_route_returns_not_found() -> None:
    with TestClient(app) as client:
        response = client.get("/nonexistent")

    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}


def test_app_factory_creates_independent_instances() -> None:
    first = create_app()
    second = create_app()

    first.state.probe = True

    assert first is not second
    assert first.state.probe is True
    assert not hasattr(second.state, "probe")
