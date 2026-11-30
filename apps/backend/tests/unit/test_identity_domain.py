from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

from contextops.modules.identity.domain import (
    SESSION_IDLE_TIMEOUT,
    SESSION_LIFETIME,
    SESSION_TOUCH_INTERVAL,
    LoginUser,
    Role,
    Session,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def test_session_expiry_revocation_and_touch_boundaries() -> None:
    session = Session(
        UUID(int=1), UUID(int=2), UUID(int=3), NOW, NOW, NOW + SESSION_LIFETIME
    )
    assert session.is_valid_at(NOW + SESSION_IDLE_TIMEOUT - timedelta(microseconds=1))
    assert not session.is_valid_at(NOW + SESSION_IDLE_TIMEOUT)
    assert not session.should_touch_at(
        NOW + SESSION_TOUCH_INTERVAL - timedelta(microseconds=1)
    )
    assert session.should_touch_at(NOW + SESSION_TOUCH_INTERVAL)
    assert not replace(session, revoked_at=NOW).is_valid_at(NOW)
    last_seen = session.expires_at - timedelta(minutes=1)
    assert not replace(session, last_seen_at=last_seen).is_valid_at(session.expires_at)


def test_temporary_password_expiration_and_secret_repr() -> None:
    login = LoginUser(
        UUID(int=1), UUID(int=2), Role.EMPLOYEE, "fixture-secret", True, NOW
    )
    assert not login.temporary_password_expired_at(NOW - timedelta(microseconds=1))
    assert login.temporary_password_expired_at(NOW)
    assert not replace(login, must_change_password=False).temporary_password_expired_at(
        NOW
    )
    assert not replace(
        login, temporary_password_expires_at=None
    ).temporary_password_expired_at(NOW)
    assert "fixture-secret" not in repr(login)
