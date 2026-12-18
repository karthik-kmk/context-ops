import asyncio
import os
from uuid import UUID, uuid4

import psycopg
import pytest
from test_auth_api import csrf_headers, login, seed_user
from test_document_upload_api import DOCUMENTS, client_for, upload
from test_document_upload_api import inspector as inspector
from test_document_upload_api import pytestmark as pytestmark

from contextops.bootstrap.maintenance import connect, run_batch
from contextops.modules.documents.local_storage import LocalDocumentStorage
from contextops.modules.documents.storage import source_key


def test_cleanup(tmp_path, inspector):
    storage = LocalDocumentStorage(tmp_path)
    owner = seed_user()
    other = seed_user()

    def tick():
        return asyncio.run(run_batch(storage, storage.scan_sources()))

    with client_for(tmp_path) as client:
        login(client, owner.email)
        headers = csrf_headers(client)
        deleted = upload(client, headers).json()
        inspector.execute(
            """INSERT INTO knowledge.document_chunks
            (tenant_id,document_id,document_version_id,position,content,section_path,
             section_heading,page_references,token_count,embedding_input_token_count,content_hash,embedding)
            SELECT %s,%s,%s,0,content,section_path,section_heading,page_references,
                token_count,embedding_input_token_count,content_hash,embedding
            FROM knowledge.document_chunks LIMIT 1""",
            (owner.tenant_id, deleted["id"], deleted["latest_version_id"]),
        )
        assert (
            client.delete(f"{DOCUMENTS}/{deleted['id']}", headers=headers).status_code
            == 204
        )
        login(client, other.email)
        live = upload(client, csrf_headers(client)).json()

    def path(receipt):
        return tmp_path / source_key(
            owner.tenant_id, UUID(receipt["id"]), UUID(receipt["latest_version_id"])
        )

    orphan = tmp_path / source_key(owner.tenant_id, uuid4(), uuid4())
    orphan.parent.mkdir(parents=True)
    orphan.write_bytes(b"fixture")
    for item in (path(deleted), path(live), orphan):
        os.utime(item, (1, 1))
    link = tmp_path / source_key(owner.tenant_id, uuid4(), uuid4())
    link.parent.mkdir(parents=True)
    link.symlink_to(path(live))
    tick()
    assert path(deleted).exists() and path(live).exists()
    with connect() as db:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute("SELECT payload FROM actions.action_versions")
        key, token = db.execute("SELECT * FROM infra.claim_source()").fetchone()
        assert key == orphan.relative_to(tmp_path).as_posix()
        assert not db.execute("SELECT * FROM infra.claim_source()").fetchone()
        inspector.execute(
            "UPDATE infra.source_cleanup SET available_at=now()-interval '1 second' WHERE token=%s",
            (token,),
        )
        db.execute("SELECT infra.finish_source(%s,true)", (token,))
        with pytest.raises(psycopg.errors.RaiseException):
            inspector.execute(
                "UPDATE knowledge.document_versions SET storage_key=%s WHERE id=%s",
                (key, live["latest_version_id"]),
            )
    inspector.execute(
        "UPDATE knowledge.documents SET deleted_at=now()-interval '2 hours' WHERE id=%s",
        (deleted["id"],),
    )
    inspector.execute(
        "UPDATE infra.jobs SET owner_user_id=%s WHERE resource_id=%s",
        (other.id, deleted["id"]),
    )
    assert tick() == 1 and not orphan.exists() and path(deleted).exists()
    chunks = "SELECT count(*) FROM knowledge.document_chunks WHERE document_id=%s"
    assert inspector.execute(chunks, (deleted["id"],)).fetchone() == (1,)
    inspector.execute(
        "UPDATE infra.jobs SET owner_user_id=%s WHERE resource_id=%s",
        (owner.id, deleted["id"]),
    )
    assert tick() == 1
    assert tick() == 0
    assert inspector.execute(chunks, (deleted["id"],)).fetchone() == (0,)
    assert not path(deleted).exists() and path(live).exists() and link.is_symlink()
    assert inspector.execute(
        "SELECT status FROM infra.jobs WHERE resource_id=%s", (deleted["id"],)
    ).fetchone() == ("SUCCEEDED",)


def test_retention(inspector):
    execution = "00000000-0000-0000-0000-000000000312"

    def one(sql, *args):
        return inspector.execute(sql, args).fetchone()[0]

    inspector.execute(
        "INSERT INTO checkpoints.checkpoints(thread_id,checkpoint_id,checkpoint,metadata) VALUES(%s,'fixture','{}','{}')",
        (execution,),
    )
    event = "SELECT count(*) FROM agent.execution_events WHERE execution_id=%s"
    checkpoint = "SELECT count(*) FROM checkpoints.checkpoints WHERE thread_id=%s"
    with connect() as db:

        def sweep():
            db.execute("SELECT infra.retain_batch()")

        sweep()
        assert one(event, execution) and one(checkpoint, execution)
        inspector.execute(
            "UPDATE agent.executions SET status='COMPLETED',completed_at=now()-interval '2 days' WHERE id=%s",
            (execution,),
        )
        sweep()
        assert one(event, execution) and not one(checkpoint, execution)
        inspector.execute(
            "UPDATE agent.executions SET completed_at=now()-interval '8 days' WHERE id=%s",
            (execution,),
        )
        sweep()
        assert not one(event, execution)
        action = "00000000-0000-0000-0000-000000000510"
        inspector.execute(
            """INSERT INTO actions.action_approvals
            (tenant_id,user_id,action_id,action_version_id,approved_by_user_id,decision,payload_hash,decided_at,valid_until)
            SELECT tenant_id,user_id,action_id,id,user_id,'APPROVED',payload_hash,now(),now()+interval '1 hour'
            FROM actions.action_versions WHERE action_id=%s""",
            (action,),
        )
        inspector.execute(
            """INSERT INTO actions.action_attempts
            (tenant_id,user_id,action_id,action_version_id,approval_id,attempt_number,status,operation_key,rfc_message_id,started_at)
            SELECT tenant_id,user_id,action_id,action_version_id,id,1,'UNCERTAIN',gen_random_uuid(),'fixture',now()
            FROM actions.action_approvals WHERE action_id=%s""",
            (action,),
        )
        payload = "SELECT payload FROM actions.action_versions WHERE action_id=%s"
        attempts = "SELECT count(*) FROM actions.action_attempts WHERE action_id=%s"
        original = one(payload, action)
        inspector.execute(
            "UPDATE actions.actions SET status='UNCERTAIN',completed_at=now()-interval '91 days' WHERE id=%s",
            (action,),
        )
        inspector.execute(
            "UPDATE audit.events SET resource_id=%s,created_at=now()-interval '91 days' WHERE event_type='fixture.created'",
            (action,),
        )
        audit = "SELECT count(*) FROM audit.events WHERE resource_id=%s"
        sweep()
        assert (
            one(payload, action) == original
            and one(attempts, action)
            and one(audit, action)
        )
        inspector.execute(
            "UPDATE actions.action_attempts SET status='SUCCEEDED' WHERE action_id=%s",
            (action,),
        )
        inspector.execute(
            "UPDATE actions.actions SET status='SUCCEEDED',completed_at=now()-interval '31 days' WHERE id=%s",
            (action,),
        )
        sweep()
        assert one(payload, action) == {"redacted": True} and one(attempts, action)
        inspector.execute(
            "UPDATE actions.actions SET completed_at=now()-interval '91 days' WHERE id=%s",
            (action,),
        )
        sweep()
        sweep()
        assert not one(attempts, action)
        assert not one(audit, action)
