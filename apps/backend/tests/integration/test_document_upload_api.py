import asyncio
import os
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from secrets import token_urlsafe
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import psycopg
import pytest
from fastapi.testclient import TestClient
from httpx import Response
from psycopg import sql
from pydantic import SecretStr
from sqlalchemy import text
from test_auth_api import ORIGIN, csrf_headers, login, seed_user
from test_database import ADMIN_OTHER_TENANT, database
from test_database import pytestmark as database_mark

from contextops.bootstrap.api import create_app
from contextops.modules.documents.storage import PDF_MAX_BYTES, source_key
from contextops.modules.identity.domain import Role
from contextops.shared.config import Settings
from contextops.shared.database import AuthorizationContext

pytestmark = [
    database_mark,
    pytest.mark.skipif(sys.platform != "linux", reason="Linux storage adapter"),
]
DOCUMENTS = "/api/v1/documents"
PDF = b"%PDF-1.7\nSynthetic signature-only source for HTTP tests\n"


def client_for(root: Path, address: str = "198.51.100.82") -> TestClient:
    return TestClient(
        create_app(
            Settings(
                auth_tenant_slug="security-a",
                auth_csrf_secret=SecretStr(token_urlsafe(48)),
                auth_allowed_origins=[ORIGIN],
                document_storage_root=root,
            )
        ),
        base_url=ORIGIN,
        client=(address, 50000),
    )


@pytest.fixture
def inspector() -> Iterator[psycopg.Connection]:
    settings = Settings()
    with psycopg.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        dbname=settings.postgres_db,
        user="contextops_admin",
        password=os.environ["CONTEXTOPS_TEST_ADMIN_PASSWORD"],
        autocommit=True,
    ) as connection:
        yield connection


def upload(
    client: TestClient,
    headers: dict[str, str],
    *,
    key: str | None = None,
    payload: bytes = PDF,
    visibility: str = "PRIVATE",
    content_type: str = "application/pdf",
    **metadata: str,
) -> Response:
    return client.post(
        DOCUMENTS,
        headers={**headers, "Idempotency-Key": key or uuid4().hex},
        files={"file": ("report.pdf", payload, content_type)},
        data={"visibility": visibility, **metadata},
    )


def check_durable_rows(
    inspector: psycopg.Connection,
    root: Path,
    response: Response,
    tenant: UUID,
    owner: UUID,
    visibility: str,
    payload: bytes,
) -> None:
    assert response.status_code == 202, response.text
    body = response.json()
    assert set(body) == {
        "id",
        "name",
        "visibility",
        "status",
        "active_version_id",
        "latest_version_id",
        "created_at",
    }
    assert body["status"] == "PENDING" and body["active_version_id"] is None
    assert body["visibility"] == visibility
    assert response.headers["location"] == f"{DOCUMENTS}/{body['id']}"
    document, version = UUID(body["id"]), UUID(body["latest_version_id"])
    assert inspector.execute(
        "SELECT tenant_id, owner_user_id, visibility, active_version_id "
        "FROM knowledge.documents WHERE id = %s",
        (document,),
    ).fetchone() == (tenant, owner, visibility, None)
    expected_key = source_key(tenant, document, version)
    assert inspector.execute(
        "SELECT version_number, status, checksum, file_size_bytes, storage_key "
        "FROM knowledge.document_versions WHERE document_id = %s AND id = %s",
        (document, version),
    ).fetchone() == (1, "PENDING", sha256(payload).digest(), len(payload), expected_key)
    assert (root / expected_key).read_bytes() == payload
    jobs = inspector.execute(
        "SELECT id, tenant_id, owner_user_id, job_type, status, queue_name, max_attempts "
        "FROM infra.jobs WHERE resource_id = %s",
        (version,),
    ).fetchall()
    assert len(jobs) == 1
    job_id, *job = jobs[0]
    assert job == [tenant, owner, "DOCUMENT_INGESTION", "PENDING", "ingestion", 3]
    assert inspector.execute(
        "SELECT tenant_id, status, aggregate_id, payload FROM infra.outbox_events WHERE job_id = %s",
        (job_id,),
    ).fetchall() == [
        (tenant, "PENDING", version, {"schema_version": 1, "job_id": str(job_id)})
    ]
    assert inspector.execute(
        "SELECT tenant_id, actor_user_id, event_type, outcome, metadata FROM audit.events WHERE resource_id = %s",
        (document,),
    ).fetchall() == [(tenant, owner, "document.uploaded", "SUCCESS", {})]
    assert inspector.execute(
        "SELECT count(*) FROM knowledge.document_chunks WHERE document_id = %s",
        (document,),
    ).fetchone() == (0,)


def test_upload_roles_replay_and_isolation(
    tmp_path: Path, inspector: psycopg.Connection
) -> None:
    admin = seed_user(role=Role.ADMIN)
    employee = seed_user()
    key = uuid4().hex
    with client_for(tmp_path) as client:
        login(client, admin.email)
        admin_headers = csrf_headers(client)
        company = upload(client, admin_headers, visibility="COMPANY")
        check_durable_rows(
            inspector, tmp_path, company, admin.tenant_id, admin.id, "COMPANY", PDF
        )
        private = upload(client, admin_headers)
        check_durable_rows(
            inspector, tmp_path, private, admin.tenant_id, admin.id, "PRIVATE", PDF
        )
        login(client, employee.email)
        employee_headers = csrf_headers(client)
        denied = upload(client, employee_headers, visibility="COMPANY")
        assert denied.status_code == 403 and denied.json()["code"] == "ADMIN_REQUIRED"
        original = upload(client, employee_headers, key=key, name="  Report  ")
        check_durable_rows(
            inspector,
            tmp_path,
            original,
            employee.tenant_id,
            employee.id,
            "PRIVATE",
            PDF,
        )
        assert original.json()["name"] == "Report"
        assert (
            upload(client, employee_headers, key=key, name="Report").json()
            == original.json()
        )
        conflict = upload(
            client, employee_headers, key=key, name="Report", payload=PDF + b"changed"
        )
        assert (
            conflict.status_code == 409
            and conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
        )
        assert len(list(tmp_path.rglob("source.pdf"))) == 3
        assert not list(tmp_path.rglob("*.part"))

    async def denied_reads() -> None:
        document = UUID(original.json()["id"])
        async with database() as uow:
            for actor in (
                AuthorizationContext(admin.tenant_id, admin.id),
                ADMIN_OTHER_TENANT,
            ):
                async with uow.authenticated(actor) as session:
                    for table in ("documents", "document_upload_requests"):
                        column = "id" if table == "documents" else "document_id"
                        assert not await session.scalar(
                            text(
                                f"SELECT EXISTS (SELECT 1 FROM knowledge.{table} WHERE {column} = :id)"
                            ),
                            {"id": document},
                        )

    asyncio.run(denied_reads())


def test_upload_validation_and_security(tmp_path: Path) -> None:
    employee = seed_user()
    mandatory = seed_user(mandatory=True)
    with client_for(tmp_path, "198.51.100.83") as client:
        assert upload(client, {}).status_code == 401
        login(client, mandatory.email)
        assert (
            upload(client, csrf_headers(client)).json()["code"]
            == "PASSWORD_CHANGE_REQUIRED"
        )
        login(client, employee.email)
        headers = csrf_headers(client)
        assert upload(client, {"Origin": ORIGIN}).json()["code"] == "INVALID_CSRF"
        assert (
            upload(client, {**headers, "Origin": "https://unsupported.invalid"}).json()[
                "code"
            ]
            == "ORIGIN_DENIED"
        )
        no_file = client.post(
            DOCUMENTS,
            headers={**headers, "Idempotency-Key": "missing"},
            files={"visibility": (None, "PRIVATE")},
        )
        assert no_file.status_code == 422
        failures = [
            ({"name": "x" * 256}, 422, "VALIDATION_ERROR"),
            ({"description": "x" * 2001}, 422, "VALIDATION_ERROR"),
            ({"owner_user_id": str(uuid4())}, 422, "VALIDATION_ERROR"),
            ({"payload": b""}, 422, "INVALID_PDF_SIGNATURE"),
            ({"payload": b"invalid"}, 422, "INVALID_PDF_SIGNATURE"),
            ({"content_type": "text/plain"}, 415, "UNSUPPORTED_FILE_TYPE"),
            (
                {"payload": PDF.ljust(PDF_MAX_BYTES + 1, b" ")},
                413,
                "DOCUMENT_TOO_LARGE",
            ),
        ]
        for fields, status, code in failures:
            response = upload(client, headers, **fields)
            assert (response.status_code, response.json()["code"]) == (status, code)
        truncated = client.post(
            DOCUMENTS,
            content=b"--fixture\r\n",
            headers={
                **headers,
                "Idempotency-Key": "truncated",
                "Content-Type": "multipart/form-data; boundary=fixture",
            },
        )
        assert truncated.status_code == 422
        assert not list(tmp_path.rglob("source.pdf"))
        exact = upload(client, headers, payload=PDF.ljust(PDF_MAX_BYTES, b" "))
        assert exact.status_code == 202, exact.text
        limited = upload(client, headers)
        assert limited.status_code == 429 and limited.json()["code"] == "RATE_LIMITED"


def test_concurrent_replay(tmp_path: Path, inspector: psycopg.Connection) -> None:
    employee = seed_user()
    key = uuid4().hex
    with client_for(tmp_path, "198.51.100.85") as client:
        login(client, employee.email)
        headers = csrf_headers(client)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(upload, client, headers, key=key)
            second = pool.submit(upload, client, headers, key=key)
            receipts = [first.result(), second.result()]
        assert receipts[0].json() == receipts[1].json()
        check_durable_rows(
            inspector,
            tmp_path,
            receipts[0],
            employee.tenant_id,
            employee.id,
            "PRIVATE",
            PDF,
        )
        assert receipts[1].status_code == 202
        assert len(list(tmp_path.rglob("source.pdf"))) == 1


@pytest.mark.parametrize(
    "target", [("infra", "jobs"), ("infra", "outbox_events"), ("audit", "events")]
)
def test_definite_rollback_cleans_source(
    tmp_path: Path, inspector: psycopg.Connection, target: tuple[str, str]
) -> None:
    employee = seed_user()
    name = f"upload_failure_{uuid4().hex}"
    function = sql.Identifier("public", name)
    table = sql.Identifier(*target)
    inspector.execute(
        sql.SQL("""
        CREATE FUNCTION {}() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'synthetic upload fault' USING ERRCODE = '23514'; END
        $$
    """).format(function)
    )
    try:
        with client_for(tmp_path, "198.51.100.90") as client:
            login(client, employee.email)
            headers = csrf_headers(client)
            inspector.execute(
                sql.SQL(
                    "CREATE TRIGGER {} BEFORE INSERT ON {} FOR EACH ROW EXECUTE FUNCTION {}()"
                ).format(sql.Identifier(name), table, function)
            )
            request_id = uuid4().hex
            response = upload(client, {**headers, "X-Request-ID": request_id})
            assert (
                response.status_code == 500
                and "synthetic upload fault" not in response.text
            )
            assert not list(tmp_path.rglob("source.pdf"))
            assert inspector.execute(
                "SELECT count(*) FROM knowledge.documents WHERE owner_user_id = %s",
                (employee.id,),
            ).fetchone() == (0,)
            correlation = uuid5(NAMESPACE_URL, f"contextops:request:{request_id}")
            assert inspector.execute(
                "SELECT count(*) FROM infra.jobs WHERE correlation_id = %s",
                (correlation,),
            ).fetchone() == (0,)
    finally:
        inspector.execute(
            sql.SQL("DROP TRIGGER IF EXISTS {} ON {}").format(
                sql.Identifier(name), table
            )
        )
        inspector.execute(sql.SQL("DROP FUNCTION {}()").format(function))


def test_storage_failure_is_sanitized(tmp_path: Path) -> None:
    employee = seed_user()
    with client_for(tmp_path / "unavailable", "198.51.100.88") as client:
        login(client, employee.email)
        response = upload(client, csrf_headers(client))
        assert (
            response.status_code == 503
            and response.json()["code"] == "UPLOAD_UNAVAILABLE"
        )
        assert "unavailable" not in response.text.replace("temporarily unavailable", "")
