from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from contextops.modules.documents.domain import (
    Document,
    DocumentStatus,
    DocumentVersion,
    DocumentVersionMetadata,
    NewDocument,
    NewDocumentVersion,
    VersionStatus,
    Visibility,
)


def test_new_document_and_version_metadata_invariants() -> None:
    document = NewDocument(uuid4(), "Handbook", Visibility.PRIVATE)
    for fields in ({"name": " "}, {"name": "a" * 256}, {"description": "a" * 2001}):
        with pytest.raises(ValueError):
            replace(document, **fields)
    version = NewDocumentVersion(uuid4(), document.id, 1, "handbook.pdf", 1, bytes(32))
    for fields in (
        {"version_number": 0},
        {"original_filename": ""},
        {"file_size_bytes": 0},
        {"checksum": bytes(31)},
    ):
        with pytest.raises(ValueError):
            replace(version, **fields)


def test_status_and_active_version_respect_reindexing_and_deletion() -> None:
    now = datetime.now(UTC)
    document = Document(
        uuid4(),
        uuid4(),
        uuid4(),
        "Handbook",
        None,
        Visibility.COMPANY,
        None,
        now,
        now,
        None,
    )
    pending = DocumentVersionMetadata(
        uuid4(),
        document.tenant_id,
        document.id,
        1,
        VersionStatus.PENDING,
        False,
        None,
        0,
        None,
        None,
        now,
        None,
    )
    assert document.effective_status(pending) is DocumentStatus.PENDING
    assert (
        document.effective_status(replace(pending, status=VersionStatus.PROCESSING))
        is DocumentStatus.PROCESSING
    )
    assert (
        document.effective_status(replace(pending, status=VersionStatus.FAILED))
        is DocumentStatus.FAILED
    )
    active = DocumentVersion(
        pending.id,
        document.tenant_id,
        document.id,
        1,
        "handbook.pdf",
        1,
        VersionStatus.READY,
        None,
        0,
        None,
        None,
        now,
        None,
    )
    document = replace(document, active_version_id=active.id)
    failed_reindex = replace(
        pending, id=uuid4(), version_number=2, status=VersionStatus.FAILED
    )
    assert document.effective_status(failed_reindex) is DocumentStatus.READY
    assert document.is_active(active)
    assert not document.is_active(replace(active, status=VersionStatus.PENDING))
    assert not document.is_active(replace(active, id=uuid4()))
    assert not document.is_active(replace(active, tenant_id=uuid4()))
    with pytest.raises(ValueError, match="another document"):
        document.effective_status(replace(pending, document_id=uuid4()))
    deleted = replace(document, deleted_at=now)
    assert deleted.effective_status(pending) is DocumentStatus.DELETED
    assert not deleted.is_active(active)
