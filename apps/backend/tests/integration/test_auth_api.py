import asyncio
from datetime import UTC, datetime, timedelta
from secrets import token_urlsafe
from uuid import uuid4

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from test_database import ADMIN_OTHER_TENANT, database
from test_database import pytestmark as database_mark
from test_identity import ADMIN

from contextops.bootstrap.api import create_app
from contextops.modules.identity.auth import AuthContext, AuthError, session_digest
from contextops.modules.identity.auth_api import require_auth
from contextops.modules.identity.auth_postgres import PostgresAuthStore
from contextops.modules.identity.auth_security import ValkeyLoginLimiter
from contextops.modules.identity.domain import NewUser, Role, Session
from contextops.modules.identity.password_hashing import Argon2idPasswordHasher
from contextops.modules.identity.postgres import (
    PostgresSessionRepository,
    PostgresUserRepository,
)
from contextops.shared.config import Settings
from contextops.shared.database import AuthorizationContext

pytestmark = database_mark
ORIGIN = "https://contextops.example.invalid"
AUTH = "/api/v1/auth"
OLD = "  synthetic first password  "
NEW = "synthetic second password"


def new_client(*, valkey_port: int = 6379) -> TestClient:
    app = create_app(
        Settings(
            auth_tenant_slug="security-a",
            auth_csrf_secret=SecretStr(token_urlsafe(48)),
            auth_allowed_origins=[ORIGIN],
            valkey_port=valkey_port,
        )
    )

    @app.get("/test/protected")
    async def protected(context: AuthContext = Depends(require_auth)) -> dict[str, str]:
        return {"user_id": str(context.user_id)}

    return TestClient(app, base_url=ORIGIN, client=("198.51.100.10", 50000))


def seed_user(
    *,
    mandatory: bool = False,
    active: bool = True,
    expired: bool = False,
    role: Role = Role.EMPLOYEE,
) -> NewUser:
    user_id = uuid4()
    user = NewUser(
        user_id,
        ADMIN.tenant_id,
        f"{user_id}@example.invalid",
        "Authentication fixture",
        role=role,
        temporary_password_expires_at=datetime.now(UTC) - timedelta(hours=1)
        if expired
        else None,
    )
    encoded = Argon2idPasswordHasher().hash(OLD)

    async def seed() -> None:
        async with database() as uow, uow.authenticated(ADMIN) as session:
            repo = PostgresUserRepository(session)
            await repo.add(user, password_hash=encoded)
            if not mandatory:
                await repo.replace_password(
                    user.tenant_id, user.id, encoded, datetime.now(UTC)
                )
            if not active:
                await session.execute(
                    text("UPDATE identity.users SET status='INACTIVE' WHERE id=:id"),
                    {"id": user.id},
                )

    asyncio.run(seed())
    return user


def csrf_headers(client: TestClient) -> dict[str, str]:
    response = client.get(f"{AUTH}/csrf")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return {"Origin": ORIGIN, "X-CSRF-Token": response.json()["csrf_token"]}


def login(client: TestClient, email: str, password: str = OLD) -> str:
    response = client.post(
        f"{AUTH}/login",
        headers=csrf_headers(client),
        json={"email": email, "password": password},
    )
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    session_cookie = next(
        value
        for value in response.headers.get_list("set-cookie")
        if value.startswith("contextops_session=")
    )
    assert all(
        flag in session_cookie
        for flag in ("HttpOnly", "Secure", "SameSite=lax", "Max-Age=86400")
    )
    assert set(response.json()) == {"user", "tenant", "session_expires_at"}
    assert "password_hash" not in response.text and "token_hash" not in response.text
    token = response.cookies.get("contextops_session")
    assert token is not None
    return token


def explicit_cookie(token: str) -> dict[str, str]:
    return {"Cookie": f"contextops_session={token}"}


def test_login_logout_csrf_and_password_change(
    capsys: pytest.CaptureFixture[str],
) -> None:
    user = seed_user(mandatory=True)
    with new_client() as client:
        assert client.get(f"{AUTH}/me").json()["code"] == "UNAUTHENTICATED"
        preauth = csrf_headers(client)
        denied = client.post(
            f"{AUTH}/login",
            headers={"Origin": ORIGIN},
            json={"email": user.email, "password": OLD},
        )
        assert denied.json()["code"] == "INVALID_CSRF"
        first = login(client, " " + user.email.upper() + " ")
        profile = client.get(f"{AUTH}/me").json()
        assert profile["user"]["id"] == str(user.id)
        assert profile["user"]["must_change_password"] is True
        assert (
            client.get("/test/protected", headers=explicit_cookie(first)).json()["code"]
            == "PASSWORD_CHANGE_REQUIRED"
        )
        assert (
            client.post(f"{AUTH}/logout", headers=preauth).json()["code"]
            == "INVALID_CSRF"
        )

        first_headers = csrf_headers(client)
        first_csrf = first_headers["X-CSRF-Token"]
        assert (
            client.post(
                f"{AUTH}/logout",
                headers={**first_headers, "Origin": "https://other.example.invalid"},
            ).json()["code"]
            == "ORIGIN_DENIED"
        )
        second = login(client, user.email)
        second_headers = csrf_headers(client)
        assert (
            client.post(
                f"{AUTH}/logout",
                headers={
                    **second_headers,
                    "X-CSRF-Token": first_csrf,
                    "Cookie": f"contextops_session={second}; contextops_csrf={first_csrf}",
                },
            ).json()["code"]
            == "INVALID_CSRF"
        )
        assert client.post(f"{AUTH}/logout", headers=second_headers).status_code == 204
        assert (
            client.get(f"{AUTH}/me", headers=explicit_cookie(second)).status_code == 401
        )
        assert (
            client.get(f"{AUTH}/me", headers=explicit_cookie(first)).status_code == 200
        )

        third = login(client, user.email)
        assert (
            client.post(
                f"{AUTH}/change-password",
                headers=csrf_headers(client),
                json={"current_password": OLD, "new_password": NEW},
            ).status_code
            == 204
        )
        for token in (first, second, third):
            assert (
                client.get(f"{AUTH}/me", headers=explicit_cookie(token)).status_code
                == 401
            )

        bad = client.post(
            f"{AUTH}/login",
            headers=csrf_headers(client),
            json={"email": user.email, "password": OLD},
        )
        assert bad.status_code == 401
        assert bad.json()["code"] == "INVALID_CREDENTIALS"
        assert bad.headers["content-type"] == "application/problem+json"
        fourth = login(client, user.email, NEW)
        assert client.get(f"{AUTH}/me").json()["user"]["must_change_password"] is False
        logs = capsys.readouterr().out
        for secret in (OLD, NEW, first, second, third, fourth, first_csrf):
            assert secret not in logs


def test_invalid_login_rate_limit_and_valkey_outage() -> None:
    inactive = seed_user(active=False)
    expired = seed_user(mandatory=True, expired=True)
    with new_client() as client:

        def attempt(email: str, password: str = OLD, **headers: str) -> tuple[int, str]:
            response = client.post(
                f"{AUTH}/login",
                headers={**csrf_headers(client), **headers},
                json={"email": email, "password": password},
            )
            return response.status_code, response.json()["code"]

        assert attempt(inactive.email) == (401, "INVALID_CREDENTIALS")
        assert attempt(expired.email) == (403, "TEMPORARY_PASSWORD_EXPIRED")
        for i in range(3):
            assert attempt(
                f"unknown-{i}@example.invalid", **{"X-Forwarded-For": f"10.0.0.{i}"}
            ) == (
                401,
                "INVALID_CREDENTIALS",
            )
        assert attempt(
            "another@example.invalid", **{"X-Forwarded-For": "10.0.0.9"}
        ) == (
            429,
            "RATE_LIMITED",
        )
    with new_client(valkey_port=1) as client:
        response = client.post(
            f"{AUTH}/login",
            headers=csrf_headers(client),
            json={"email": inactive.email, "password": OLD},
        )
        assert (
            response.status_code == 503
            and response.json()["code"] == "LOGIN_UNAVAILABLE"
        )


def test_expired_sessions_touch_and_stale_credential_fence() -> None:
    user = seed_user()
    with new_client() as client:
        live_token = login(client, user.email)
        other_token = login(client, user.email)

        async def exercise() -> None:
            async with database() as uow:
                store = PostgresAuthStore(uow, "security-a")
                verified = await store.lookup(user.email)
                assert verified is not None
                live_digest, other_digest = (
                    session_digest(live_token),
                    session_digest(other_token),
                )
                assert live_digest is not None and other_digest is not None
                assert (await store.profile(live_digest)).context.user_id == user.id
                now = datetime.now(UTC)
                old = now - timedelta(minutes=6)
                tokens = token_urlsafe(32), token_urlsafe(32)
                async with uow.authenticated(
                    AuthorizationContext(user.tenant_id, user.id)
                ) as session:
                    # The app can touch last_seen but cannot alter the creation time.
                    repo = PostgresSessionRepository(session)
                    for token, seen, expiry in (
                        (tokens[0], now - timedelta(hours=3), now + timedelta(hours=1)),
                        (
                            tokens[1],
                            now - timedelta(hours=1),
                            now - timedelta(minutes=1),
                        ),
                    ):
                        digest = session_digest(token)
                        assert digest is not None
                        await repo.add(
                            Session(
                                uuid4(), user.tenant_id, user.id, seen, seen, expiry
                            ),
                            token_hash=digest,
                        )
                    touch_token = token_urlsafe(32)
                    touch_digest = session_digest(touch_token)
                    assert touch_digest is not None
                    touch_id = uuid4()
                    await repo.add(
                        Session(
                            touch_id,
                            user.tenant_id,
                            user.id,
                            old,
                            old,
                            now + timedelta(hours=1),
                        ),
                        token_hash=touch_digest,
                    )
                await store.profile(touch_digest)
                async with uow.authenticated(
                    AuthorizationContext(user.tenant_id, user.id)
                ) as session:
                    touched = await PostgresSessionRepository(session).get(
                        user.tenant_id, user.id, touch_id
                    )
                    assert touched is not None and touched.last_seen_at > old
                await store.profile(touch_digest)
                async with uow.authenticated(
                    AuthorizationContext(user.tenant_id, user.id)
                ) as session:
                    assert (
                        await PostgresSessionRepository(session).get(
                            user.tenant_id, user.id, touch_id
                        )
                        == touched
                    )

                for token in tokens:
                    digest = session_digest(token)
                    assert digest is not None
                    with pytest.raises(AuthError) as expired:
                        await store.profile(digest)
                    assert expired.value.status == 401

                encoded = Argon2idPasswordHasher().hash(NEW)
                with pytest.raises(IntegrityError):
                    await store.change_password(
                        live_digest,
                        verified,
                        encoded,
                        None,  # type: ignore[arg-type]
                    )
                assert await store.lookup(user.email) == verified
                assert (await store.profile(live_digest)).context.user_id == user.id

                async def change(digest: bytes) -> int:
                    try:
                        await store.change_password(digest, verified, encoded, uuid4())
                    except AuthError as error:
                        return error.status
                    return 204

                results = await asyncio.gather(
                    change(live_digest), change(other_digest)
                )
                assert sorted(results) == [204, 401]
                with pytest.raises(AuthError) as stale:
                    await store.issue(user.email, verified, bytes(32), uuid4(), None)
                assert stale.value.code == "INVALID_CREDENTIALS"

        asyncio.run(exercise())
        for token in (live_token, other_token):
            assert (
                client.get(f"{AUTH}/me", headers=explicit_cookie(token)).status_code
                == 401
            )
        login(client, user.email, NEW)


def test_account_counter_is_independent_of_ip() -> None:
    async def exercise() -> None:
        settings = Settings()
        email = f"{uuid4()}@example.invalid"
        async with Redis(
            host=settings.valkey_host or "valkey", port=settings.valkey_port
        ) as redis:
            limiter = ValkeyLoginLimiter(
                redis, token_urlsafe(32).encode(), "security-a"
            )
            for index in range(5):
                await limiter.check(email, f"198.51.100.{index}")
            with pytest.raises(AuthError) as limit:
                await limiter.check(email, "198.51.100.6")
            assert limit.value.status == 429
            await limiter.check("other@example.invalid", "198.51.100.6")

    asyncio.run(exercise())


def test_session_from_other_tenant_cannot_access_configured_tenant() -> None:
    token = token_urlsafe(32)
    digest = session_digest(token)
    assert digest is not None

    async def seed() -> None:
        now = datetime.now(UTC)
        identity = ADMIN_OTHER_TENANT
        async with database() as uow, uow.authenticated(identity) as session:
            await PostgresSessionRepository(session).add(
                Session(
                    uuid4(),
                    identity.tenant_id,
                    identity.user_id,
                    now,
                    now,
                    now + timedelta(hours=1),
                ),
                token_hash=digest,
            )

    asyncio.run(seed())
    with new_client() as client:
        assert (
            client.get(f"{AUTH}/me", headers=explicit_cookie(token)).status_code == 401
        )
