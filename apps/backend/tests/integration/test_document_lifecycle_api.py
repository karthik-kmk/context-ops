import asyncio
from collections.abc import AsyncIterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg import sql
from test_auth_api import csrf_headers, login, seed_user
from test_database import pytestmark as database_mark
from test_document_upload_api import DOCUMENTS, PDF, client_for, upload
from test_document_upload_api import inspector as inspector

from contextops.modules.documents.local_storage import LocalDocumentStorage
from contextops.modules.documents.storage import StoredSource
from contextops.modules.identity.domain import Role

pytestmark = database_mark


def test_document_read_filters_cursor_and_private_access(tmp_path: Path) -> None:
    admin = seed_user(role=Role.ADMIN)
    employee = seed_user()
    with client_for(tmp_path, "198.51.100.94") as client:
        assert client.get(DOCUMENTS).status_code == 401
        login(client, admin.email)
        headers = csrf_headers(client)
        company = upload(client, headers, visibility="COMPANY", name="Lifecycle manual")
        assert company.status_code == 202
        private = upload(client, headers, name="Lifecycle private")
        assert private.status_code == 202
        identifiers = {company.json()["id"], private.json()["id"]}
        first = client.get(DOCUMENTS, params={"q": "LIFECYCLE", "limit": 1}).json()
        assert first["has_more"]
        cursor = first["next_cursor"]
        second = client.get(
            DOCUMENTS, params={"q": "lifecycle", "limit": 1, "cursor": cursor}
        ).json()
        assert {first["items"][0]["id"], second["items"][0]["id"]} == identifiers
        assert not second["has_more"]
        assert (
            client.get(DOCUMENTS, params={"q": "other", "cursor": cursor}).status_code
            == 400
        )
        login(client, employee.email)
        assert (
            client.get(
                DOCUMENTS, params={"q": "lifecycle", "cursor": cursor}
            ).status_code
            == 400
        )
        visible = client.get(
            DOCUMENTS,
            params={"q": "lifecycle", "visibility": "COMPANY", "status": "PENDING"},
        )
        assert [item["id"] for item in visible.json()["items"]] == [
            company.json()["id"]
        ]
        assert not client.get(
            DOCUMENTS, params={"q": "lifecycle", "status": "READY"}
        ).json()["items"]
        detail = client.get(company.headers["location"]).json()
        assert detail["status"] == "PENDING"
        assert detail["latest_version"]["id"] == company.json()["latest_version_id"]
        assert detail["active_version"] is None
        history = client.get(
            company.headers["location"] + "/versions", params={"limit": 1}
        )
        assert history.status_code == 200
        assert history.json()["items"][0]["status"] == "PENDING"
        assert client.get(private.headers["location"]).status_code == 404
        assert client.get(private.headers["location"] + "/versions").status_code == 404
        denied = client.get(
            private.headers["location"] + "/download",
            params={
                "version_id": private.json()["latest_version_id"],
            },
        )
        assert (
            denied.status_code == 404 and denied.json()["code"] == "DOCUMENT_NOT_FOUND"
        )


def test_delete_during_reindex_copy_prevents_publication(
    tmp_path: Path,
    inspector: psycopg.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin = seed_user(role=Role.ADMIN)
    with client_for(tmp_path, "198.51.100.98") as client:
        login(client, admin.email)
        headers = csrf_headers(client)
        uploaded = upload(client, headers)
        assert uploaded.status_code == 202
        document_id = uploaded.json()["id"]
        source_version = UUID(uploaded.json()["latest_version_id"])
        url = uploaded.headers["location"]
        inspector.execute(
            "UPDATE knowledge.document_versions SET status = 'READY' WHERE id = %s",
            (source_version,),
        )
        inspector.execute(
            "UPDATE knowledge.documents SET active_version_id = %s WHERE id = %s",
            (source_version, document_id),
        )
        copied, resume = Event(), Event()
        original_put = LocalDocumentStorage.put

        async def pause_after_copy(
            storage: LocalDocumentStorage,
            key: str,
            chunks: AsyncIterable[bytes],
        ) -> StoredSource:
            result = await original_put(storage, key, chunks)
            copied.set()
            assert await asyncio.to_thread(resume.wait, 10)
            return result

        monkeypatch.setattr(LocalDocumentStorage, "put", pause_after_copy)
        with ThreadPoolExecutor(max_workers=1) as pool:
            reindex = pool.submit(
                client.post,
                url + "/reindex",
                headers={
                    **headers,
                    "Idempotency-Key": uuid4().hex,
                },
            )
            try:
                assert copied.wait(10), "Reindex did not reach the source-copy boundary"
                assert len(list(tmp_path.rglob("source.pdf"))) == 2
                assert client.delete(url, headers=headers).status_code == 204
            finally:
                resume.set()
            response = reindex.result(timeout=10)
        assert (
            response.status_code == 404
            and response.json()["code"] == "DOCUMENT_NOT_FOUND"
        )
        assert [path.read_bytes() for path in tmp_path.rglob("source.pdf")] == [PDF]
        assert inspector.execute(
            "SELECT id FROM knowledge.document_versions WHERE document_id = %s",
            (document_id,),
        ).fetchall() == [(source_version,)]
        assert inspector.execute(
            "SELECT count(*) FROM knowledge.document_lifecycle_requests WHERE document_id = %s",
            (document_id,),
        ).fetchone() == (0,)
        assert inspector.execute(
            "SELECT job_type FROM infra.jobs WHERE resource_id IN (%s, %s) ORDER BY job_type",
            (document_id, source_version),
        ).fetchall() == [("DOCUMENT_CLEANUP",), ("DOCUMENT_INGESTION",)]


def test_download_reindex_and_delete(
    tmp_path: Path, inspector: psycopg.Connection
) -> None:
    admin = seed_user(role=Role.ADMIN)
    employee = seed_user()
    with client_for(tmp_path, "198.51.100.95") as client:
        login(client, admin.email)
        headers = csrf_headers(client)
        uploaded = upload(client, headers, visibility="COMPANY")
        assert uploaded.status_code == 202
        url = uploaded.headers["location"]
        document, initial = uploaded.json()["id"], uploaded.json()["latest_version_id"]
        inspector.execute(
            "UPDATE knowledge.document_versions SET status = 'READY', page_count = 1 WHERE id = %s",
            (initial,),
        )
        inspector.execute(
            "UPDATE knowledge.documents SET active_version_id = %s WHERE id = %s",
            (initial, document),
        )
        inspector.execute(
            "UPDATE infra.jobs SET status = 'SUCCEEDED' WHERE resource_id = %s",
            (initial,),
        )
        request = {**headers, "Idempotency-Key": uuid4().hex}
        assert (
            client.post(
                url + "/reindex", headers={"Idempotency-Key": "missing-csrf"}
            ).status_code
            == 403
        )
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(
                pool.map(
                    lambda _: client.post(url + "/reindex", headers=request), range(2)
                )
            )
        assert [result.status_code for result in results] == [202, 202], [
            result.text for result in results
        ]
        assert results[0].json() == results[1].json()
        staged = results[0].json()["version_id"]
        assert staged != initial and results[0].json()["version_number"] == 2
        assert len(list(tmp_path.rglob("source.pdf"))) == 2
        assert all(path.read_bytes() == PDF for path in tmp_path.rglob("source.pdf"))
        assert (
            client.post(
                url + "/retry", headers={**headers, "Idempotency-Key": "busy"}
            ).json()["code"]
            == "INGESTION_ALREADY_ACTIVE"
        )
        login(client, employee.email)
        employee_headers = csrf_headers(client)
        assert client.delete(url, headers=employee_headers).status_code == 403
        for selection in ("", f"?version_id={staged}"):
            response = client.get(url + "/download" + selection)
            assert response.status_code == 200 and response.content == PDF
            assert response.headers["cache-control"] == "private, no-store"
            assert response.headers["content-type"] == "application/pdf"
            assert response.headers["content-disposition"].endswith("report.pdf")
        assert (
            client.get(url + f"/download?version_id={uuid4()}").json()["code"]
            == "DOCUMENT_FILE_UNAVAILABLE"
        )
        page = client.get(url + "/versions", params={"limit": 1}).json()
        assert page["items"][0]["id"] == staged
        next_page = client.get(
            url + "/versions", params={"limit": 1, "cursor": page["next_cursor"]}
        ).json()
        assert next_page["items"][0]["id"] == initial
        detail = client.get(url).json()
        assert detail["status"] == "READY" and detail["active_version"]["id"] == initial
        inspector.execute(
            "UPDATE knowledge.document_versions SET status = 'FAILED' WHERE id = %s",
            (staged,),
        )
        failed = client.get(url).json()
        assert (
            failed["active_version"]["id"] == initial
            and failed["latest_version"]["status"] == "FAILED"
        )
        inspector.execute(
            "UPDATE knowledge.document_versions SET status = 'PROCESSING' WHERE id = %s",
            (staged,),
        )
        login(client, admin.email)
        headers = csrf_headers(client)
        assert (
            client.delete(
                url, headers={**headers, "Origin": "https://invalid.example"}
            ).status_code
            == 403
        )
        with ThreadPoolExecutor(max_workers=2) as pool:
            deletes = list(
                pool.map(lambda _: client.delete(url, headers=headers), range(2))
            )
        assert sorted(result.status_code for result in deletes) == [204, 404]
        for suffix in ("", "/download", "/versions"):
            assert client.get(url + suffix).status_code == 404
        assert not client.get(DOCUMENTS, params={"q": "report"}).json()["items"]
        assert len(list(tmp_path.rglob("source.pdf"))) == 2

        assert inspector.execute(
            "SELECT status FROM knowledge.document_versions WHERE id = %s",
            (staged,),
        ).fetchone() == ("CANCELLED",)
        assert inspector.execute(
            """
            SELECT j.status, o.status FROM infra.jobs j JOIN infra.outbox_events o ON o.job_id = j.id
            WHERE j.resource_id = %s AND j.job_type = 'DOCUMENT_REINDEX'
        """,
            (staged,),
        ).fetchall() == [("CANCELLED", "FAILED")]
        assert inspector.execute(
            """
            SELECT j.status, o.status FROM infra.jobs j JOIN infra.outbox_events o ON o.job_id = j.id
            WHERE j.resource_id = %s AND j.job_type = 'DOCUMENT_CLEANUP'
        """,
            (document,),
        ).fetchall() == [("PENDING", "PENDING")]
        assert inspector.execute(
            """
            SELECT event_type FROM audit.events WHERE resource_id = %s ORDER BY event_type
        """,
            (document,),
        ).fetchall() == [
            ("document.deleted",),
            ("document.reindex_requested",),
            ("document.uploaded",),
        ]


def test_retry_and_missing_download(
    tmp_path: Path, inspector: psycopg.Connection
) -> None:
    employee = seed_user()
    with client_for(tmp_path, "198.51.100.96") as client:
        login(client, employee.email)
        headers = csrf_headers(client)
        uploaded = upload(client, headers)
        assert uploaded.status_code == 202
        url = uploaded.headers["location"]
        version = uploaded.json()["latest_version_id"]
        inspector.execute(
            "UPDATE knowledge.document_versions SET status = 'FAILED', error_code = 'PARSING_FAILED' WHERE id = %s",
            (version,),
        )
        inspector.execute(
            "UPDATE infra.jobs SET status = 'FAILED' WHERE resource_id = %s", (version,)
        )
        key = {**headers, "Idempotency-Key": uuid4().hex}
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.map(
                lambda _: client.post(url + "/retry", headers=key), range(2)
            )
        assert first.status_code == 202, first.text
        assert (
            first.json()["version_id"] == version
            and first.json()["version_number"] == 1
        )
        assert second.status_code == 202 and second.json() == first.json()
        other = upload(client, headers)
        assert other.status_code == 202
        conflict = client.post(other.headers["location"] + "/retry", headers=key)
        assert (
            conflict.status_code == 409
            and conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
        )
        assert inspector.execute(
            "SELECT ingestion_generation, status, error_code FROM knowledge.document_versions WHERE id = %s",
            (version,),
        ).fetchone() == (2, "PENDING", None)
        assert inspector.execute(
            """
            SELECT count(*) FROM infra.jobs j JOIN infra.outbox_events o ON o.job_id = j.id
            WHERE j.resource_id = %s AND j.status = 'PENDING' AND o.status = 'PENDING'
        """,
            (version,),
        ).fetchone() == (1,)
        assert client.get(url + "/download").content == PDF
        next(tmp_path.rglob(f"{version}/source.pdf")).unlink()
        assert (
            client.get(url + "/download").json()["code"] == "DOCUMENT_FILE_UNAVAILABLE"
        )


def test_delete_racing_retry_leaves_no_eligible_job(
    tmp_path: Path, inspector: psycopg.Connection
) -> None:
    owner = seed_user()
    with client_for(tmp_path, "198.51.100.98") as client:
        login(client, owner.email)
        headers = csrf_headers(client)
        uploaded = upload(client, headers)
        assert uploaded.status_code == 202
        url, version = (
            uploaded.headers["location"],
            uploaded.json()["latest_version_id"],
        )
        with inspector.transaction():
            inspector.execute(
                "UPDATE knowledge.document_versions SET status='FAILED' WHERE id=%s",
                (version,),
            )
            inspector.execute(
                "UPDATE infra.jobs SET status='FAILED' WHERE resource_id=%s", (version,)
            )
        with ThreadPoolExecutor(max_workers=2) as pool:
            retry = pool.submit(
                client.post,
                url + "/retry",
                headers={**headers, "Idempotency-Key": uuid4().hex},
            )
            delete = pool.submit(client.delete, url, headers=headers)
            assert delete.result().status_code == 204
            assert retry.result().status_code in (202, 404)
        assert client.get(url).status_code == 404
        assert inspector.execute(
            "SELECT count(*) FROM infra.jobs WHERE resource_id=%s "
            "AND status IN ('PENDING', 'QUEUED', 'RUNNING', 'RETRY_WAIT')",
            (version,),
        ).fetchone() == (0,)


def test_reindex_rollback_removes_only_new_copy(
    tmp_path: Path, inspector: psycopg.Connection
) -> None:
    admin = seed_user(role=Role.ADMIN)
    with client_for(tmp_path, "198.51.100.97") as client:
        login(client, admin.email)
        headers = csrf_headers(client)
        uploaded = upload(client, headers)
        assert uploaded.status_code == 202
        document, version = uploaded.json()["id"], uploaded.json()["latest_version_id"]
        inspector.execute(
            "UPDATE knowledge.document_versions SET status = 'READY' WHERE id = %s",
            (version,),
        )
        inspector.execute(
            "UPDATE knowledge.documents SET active_version_id = %s WHERE id = %s",
            (version, document),
        )
        fixture = sql.Identifier(f"reindex_failure_{uuid4().hex}")
        inspector.execute(
            sql.SQL("""
            CREATE FUNCTION public.{}() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'synthetic reindex failure' USING ERRCODE = '23514'; END
            $$
        """).format(fixture)
        )
        try:
            inspector.execute(
                sql.SQL("""
                CREATE TRIGGER {} BEFORE INSERT ON audit.events
                FOR EACH ROW WHEN (NEW.event_type = 'document.reindex_requested')
                EXECUTE FUNCTION public.{}()
            """).format(fixture, fixture)
            )
            result = client.post(
                uploaded.headers["location"] + "/reindex",
                headers={**headers, "Idempotency-Key": uuid4().hex},
            )
            assert result.status_code == 500
            assert [path.read_bytes() for path in tmp_path.rglob("source.pdf")] == [PDF]
            assert inspector.execute(
                """
                SELECT id FROM knowledge.document_versions WHERE document_id = %s
            """,
                (document,),
            ).fetchall() == [(UUID(version),)]
            assert inspector.execute(
                """
                SELECT count(*) FROM knowledge.document_lifecycle_requests WHERE document_id = %s
            """,
                (document,),
            ).fetchone() == (0,)
        finally:
            inspector.execute(
                sql.SQL("DROP TRIGGER IF EXISTS {} ON audit.events").format(fixture)
            )
            inspector.execute(sql.SQL("DROP FUNCTION public.{}()").format(fixture))
