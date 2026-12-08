from unittest.mock import Mock

import pytest

from contextops.modules.documents.lifecycle_api import DocumentHttp
from contextops.modules.identity.auth import AuthError


def test_document_cursor_rejects_tampering_and_different_scope() -> None:
    http = DocumentHttp(Mock(), bytes(range(32)), Mock())
    original_scope = ["document-versions-v1", "tenant", "user", "document"]
    cursor = http.cursor(original_scope, [7])
    assert http.position(original_scope, cursor) == [7]

    changed = ("A" if cursor[0] != "A" else "B") + cursor[1:]
    for scope, token in (
        (original_scope, changed),
        (["document-versions-v1", "tenant", "other-user", "document"], cursor),
        (["document-versions-v1", "tenant", "user", "other-document"], cursor),
        (original_scope, "invalid!"),
    ):
        with pytest.raises(AuthError) as error:
            http.position(scope, token)
        assert (error.value.status, error.value.code) == (400, "INVALID_CURSOR")
