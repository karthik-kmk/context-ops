import asyncio
from secrets import token_urlsafe
from unittest.mock import create_autospec
from uuid import uuid4

import pytest
from pydantic import ValidationError

from contextops.modules.identity.auth import (
    AuthContext,
    Authentication,
    AuthError,
    AuthStore,
    LoginLimiter,
    session_digest,
)
from contextops.modules.identity.auth_security import CsrfTokens
from contextops.modules.identity.domain import Role
from contextops.modules.identity.ports import PasswordHashing
from contextops.shared.config import Settings


def test_csrf_signature_rotation_and_expiration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("contextops.modules.identity.auth_security.time", lambda: 1000)
    csrf = CsrfTokens(b"secret" * 8)
    preauth = csrf.issue(None)
    first, second = token_urlsafe(32), token_urlsafe(32)
    assert session_digest(first) is not None
    assert session_digest("invalid") is None
    assert csrf.valid(preauth, preauth, None)
    assert not csrf.valid(preauth, preauth, first)
    token = csrf.issue(first)
    assert csrf.valid(token, token, first)
    assert not csrf.valid(token, preauth, first)
    assert not csrf.valid(token, token, second)
    assert not csrf.valid(None, token, first)
    bad_token = token[:-1] + ("0" if token[-1] != "0" else "1")
    assert not csrf.valid(bad_token, bad_token, first)
    monkeypatch.setattr("contextops.modules.identity.auth_security.time", lambda: 4600)
    assert not csrf.valid(token, token, first)


def test_insecure_cookie_policy_and_mandatory_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CONTEXTOPS_ENV", "production")
    with pytest.raises(ValidationError):
        Settings(auth_allow_insecure_cookie=True)
    context = AuthContext(uuid4(), uuid4(), Role.EMPLOYEE, uuid4(), True)
    with pytest.raises(AuthError) as error:
        context.require_password_changed()
    assert error.value.code == "PASSWORD_CHANGE_REQUIRED"


def test_unknown_login_runs_dummy_verification_and_returns_generic_error() -> None:
    store = create_autospec(AuthStore, instance=True)
    store.lookup.return_value = None
    hasher = create_autospec(PasswordHashing, instance=True)
    hasher.verify.return_value = True
    limiter = create_autospec(LoginLimiter, instance=True)
    correlation = uuid4()
    authentication = Authentication(store, hasher, limiter, "synthetic-dummy-hash")

    with pytest.raises(AuthError) as rejected:
        asyncio.run(
            authentication.login(
                " Unknown@Example.Invalid ", "dummy password", "127.0.0.1", correlation
            )
        )

    assert rejected.value.status == 401 and rejected.value.code == "INVALID_CREDENTIALS"
    limiter.check.assert_awaited_once_with("unknown@example.invalid", "127.0.0.1")
    hasher.verify.assert_called_once_with("dummy password", "synthetic-dummy-hash")
    store.record_failed_login.assert_awaited_once_with(correlation)
    store.issue.assert_not_called()
