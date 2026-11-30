import asyncio
from datetime import UTC, datetime, timedelta
from secrets import token_urlsafe
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from test_auth_api import (
    csrf_headers,
    explicit_cookie,
    login,
    new_client,
    seed_user,
)
from test_database import ADMIN_OTHER_TENANT, EMPLOYEE_A, database
from test_database import pytestmark as database_mark

from contextops.modules.identity.auth import AuthContext, AuthError, session_digest
from contextops.modules.identity.domain import Role, Session, Status
from contextops.modules.identity.employees import (
    EmployeeActor,
    EmployeeChange,
    EmployeeChangeRequest,
)
from contextops.modules.identity.employees_postgres import PostgresEmployeeStore
from contextops.modules.identity.postgres import PostgresSessionRepository
from contextops.shared.database import AuthorizationContext, UnitOfWork

pytestmark = database_mark
EMPLOYEES = "/api/v1/employees"


def test_directory_credentials_roles_and_denials(
    capsys: pytest.CaptureFixture[str],
) -> None:
    admin = seed_user(role=Role.ADMIN)
    employee = seed_user()
    mandatory = seed_user(role=Role.ADMIN, mandatory=True)
    with new_client() as client:
        assert client.get(EMPLOYEES).status_code == 401
        assert (
            client.options(
                EMPLOYEES + "/x/role",
                headers={
                    "Origin": "https://contextops.example.invalid",
                    "Access-Control-Request-Method": "PATCH",
                },
            ).status_code
            == 200
        )
        login(client, employee.email)
        assert client.get(EMPLOYEES).json()["code"] == "ADMIN_REQUIRED"
        login(client, mandatory.email)
        assert client.get(EMPLOYEES).json()["code"] == "PASSWORD_CHANGE_REQUIRED"
        login(client, admin.email)
        headers = csrf_headers(client)
        prefix = f"directory-{uuid4()}"
        body = {"email": f"{prefix}-a@EXAMPLE.INVALID", "full_name": "  Directory A  "}
        assert (
            client.post(
                EMPLOYEES, json=body, headers={"Origin": headers["Origin"]}
            ).json()["code"]
            == "INVALID_CSRF"
        )
        assert (
            client.post(
                EMPLOYEES, json=body, headers={**headers, "X-CSRF-Token": "invalid"}
            ).status_code
            == 403
        )
        created = client.post(EMPLOYEES, json=body, headers=headers)
        assert created.status_code == 201, created.text
        password = created.json()["temporary_password"]
        resource = created.json()["employee"]
        employee_id = resource["id"]
        assert resource["email"] == body["email"].lower()
        assert resource["full_name"] == "Directory A"
        assert resource["must_change_password"] is True
        expiry = datetime.fromisoformat(created.json()["expires_at"])
        assert (
            timedelta(hours=23, minutes=59)
            < expiry - datetime.now(UTC)
            <= timedelta(hours=24)
        )
        assert created.headers["cache-control"] == "no-store"
        assert (
            client.post(EMPLOYEES, json=body, headers=headers).json()["code"]
            == "DUPLICATE_EMAIL"
        )
        other = client.post(
            EMPLOYEES,
            json={"email": f"{prefix}-b@example.invalid", "full_name": "Directory B"},
            headers=headers,
        )
        assert other.status_code == 201
        page = client.get(EMPLOYEES, params={"q": prefix, "limit": 1}).json()
        assert (
            page["has_more"]
            and page["items"][0]["id"] == other.json()["employee"]["id"]
        )
        cursor = page["next_cursor"]
        next_page = client.get(
            EMPLOYEES, params={"q": prefix, "limit": 1, "cursor": cursor}
        ).json()
        assert next_page == {
            "items": [resource],
            "has_more": False,
            "next_cursor": None,
        }
        assert (
            client.get(EMPLOYEES, params={"q": "different", "cursor": cursor}).json()[
                "code"
            ]
            == "INVALID_CURSOR"
        )
        assert client.get(EMPLOYEES, params={"cursor": "bad"}).status_code == 400
        assert (
            client.get(f"{EMPLOYEES}/{ADMIN_OTHER_TENANT.user_id}").status_code == 404
        )
        assert (
            client.post(
                f"{EMPLOYEES}/{ADMIN_OTHER_TENANT.user_id}/deactivate", headers=headers
            ).status_code
            == 404
        )
        assert "temporary_password" not in client.get(f"{EMPLOYEES}/{employee_id}").text
        assert (
            client.patch(
                f"{EMPLOYEES}/{employee_id}/role",
                headers=headers,
                json={"role": "ADMIN"},
            ).json()["role"]
            == "ADMIN"
        )
        for suffix in ("deactivate", "reset-password"):
            assert (
                client.post(f"{EMPLOYEES}/{admin.id}/{suffix}", headers=headers).json()[
                    "code"
                ]
                == "SELF_MANAGEMENT_FORBIDDEN"
            )
        assert (
            client.patch(
                f"{EMPLOYEES}/{admin.id}/role",
                headers=headers,
                json={"role": "EMPLOYEE"},
            ).json()["code"]
            == "SELF_MANAGEMENT_FORBIDDEN"
        )

        with new_client() as target:
            first = login(target, resource["email"], password)
            reset = client.post(
                f"{EMPLOYEES}/{employee_id}/reset-password", headers=headers
            )
            assert reset.status_code == 200, reset.text
            replacement = reset.json()["temporary_password"]
            assert (
                replacement != password and reset.headers["cache-control"] == "no-store"
            )
            assert (
                target.get(
                    "/api/v1/auth/me", headers=explicit_cookie(first)
                ).status_code
                == 401
            )
            target.cookies.clear()
            second = login(target, resource["email"], replacement)
            inactive = client.post(
                f"{EMPLOYEES}/{employee_id}/deactivate", headers=headers
            )
            assert (
                inactive.status_code == 200 and inactive.json()["status"] == "INACTIVE"
            )
            assert (
                client.get(
                    EMPLOYEES,
                    params={"q": prefix, "status": "INACTIVE", "role": "ADMIN"},
                ).json()["items"][0]["id"]
                == employee_id
            )
            assert (
                client.post(
                    f"{EMPLOYEES}/{employee_id}/reactivate", headers=headers
                ).json()["status"]
                == "ACTIVE"
            )
            assert (
                target.get(
                    "/api/v1/auth/me", headers=explicit_cookie(second)
                ).status_code
                == 401
            )
        captured = capsys.readouterr()
        assert all(
            value not in captured.out + captured.err
            for value in (password, replacement, first, second)
        )


async def seed_session(
    uow: UnitOfWork, identity: AuthorizationContext, role: Role
) -> EmployeeActor:
    hash_ = session_digest(token_urlsafe(32))
    assert hash_ is not None
    now = datetime.now(UTC)
    session_id = uuid4()
    async with uow.authenticated(identity) as session:
        await PostgresSessionRepository(session).add(
            Session(
                session_id,
                identity.tenant_id,
                identity.user_id,
                now,
                now,
                now + timedelta(hours=1),
            ),
            token_hash=hash_,
        )
    return EmployeeActor(
        AuthContext(identity.tenant_id, identity.user_id, role, session_id, False),
        hash_,
    )


def test_last_admin_function_denials_and_concurrent_changes() -> None:
    first, second = seed_user(role=Role.ADMIN), seed_user(role=Role.ADMIN)
    third, fourth = seed_user(role=Role.ADMIN), seed_user(role=Role.ADMIN)

    async def exercise() -> None:
        async with database(pool_size=3) as uow:
            store = PostgresEmployeeStore(uow)
            async with uow.authenticated(ADMIN_OTHER_TENANT) as session:
                await session.execute(
                    text(
                        "UPDATE identity.users SET must_change_password=false WHERE id=:id"
                    ),
                    {"id": ADMIN_OTHER_TENANT.user_id},
                )
            only = await seed_session(uow, ADMIN_OTHER_TENANT, Role.ADMIN)
            for change in (
                EmployeeChangeRequest(EmployeeChange.ROLE, Role.EMPLOYEE),
                EmployeeChangeRequest(EmployeeChange.DEACTIVATE),
            ):
                with pytest.raises(AuthError) as rejected:
                    await store.change(only, only.context.user_id, change, uuid4())
                assert rejected.value.code == "LAST_ACTIVE_ADMIN"

            for context in (EMPLOYEE_A, ADMIN_OTHER_TENANT, None):
                scope = uow.authenticated(context) if context else uow.unscoped()
                with pytest.raises(DBAPIError) as denied:
                    async with scope as session:
                        await session.execute(
                            text("SELECT identity.revoke_employee_sessions(:target)"),
                            {"target": EMPLOYEE_A.user_id},
                        )
                assert denied.value.orig.sqlstate == "42501"

            async with uow.authenticated(EMPLOYEE_A) as session:
                assert not await session.scalar(
                    text("SELECT identity.lock_employee_lifecycle()")
                )
            for a, b, change in (
                (
                    first,
                    second,
                    EmployeeChangeRequest(EmployeeChange.ROLE, Role.EMPLOYEE),
                ),
                (third, fourth, EmployeeChangeRequest(EmployeeChange.DEACTIVATE)),
            ):
                left = await seed_session(
                    uow, AuthorizationContext(a.tenant_id, a.id), Role.ADMIN
                )
                right = await seed_session(
                    uow, AuthorizationContext(b.tenant_id, b.id), Role.ADMIN
                )

                async def attempt(actor: EmployeeActor, target: UUID) -> int:
                    try:
                        await store.change(actor, target, change, uuid4())
                    except AuthError as error:
                        return error.status
                    return 200

                async with asyncio.timeout(8):
                    results = await asyncio.gather(
                        attempt(left, b.id), attempt(right, a.id)
                    )
                assert results.count(200) == 1
                winner = left if results[0] == 200 else right
                profile = await store.get(winner, winner.context.user_id)
                assert (profile.role, profile.status) == (Role.ADMIN, Status.ACTIVE)

    asyncio.run(exercise())


def test_rollback_preserves_employee_sessions_and_audit() -> None:
    admin, user = seed_user(role=Role.ADMIN), seed_user()
    target = AuthorizationContext(user.tenant_id, user.id)

    async def exercise() -> None:
        async with database() as uow:
            actor = await seed_session(
                uow, AuthorizationContext(admin.tenant_id, admin.id), Role.ADMIN
            )
            employee = await seed_session(uow, target, Role.EMPLOYEE)
            store = PostgresEmployeeStore(uow)
            with pytest.raises(IntegrityError):
                await store.change(
                    actor,
                    user.id,
                    EmployeeChangeRequest(EmployeeChange.DEACTIVATE),
                    None,  # type: ignore[arg-type]
                )
            assert (await store.get(actor, user.id)).status is Status.ACTIVE
            async with uow.authenticated(target) as session:
                row = await PostgresSessionRepository(session).get(
                    user.tenant_id, user.id, employee.context.session_id
                )
                assert row is not None and row.revoked_at is None
            async with uow.authenticated(
                AuthorizationContext(admin.tenant_id, admin.id)
            ) as session:
                assert not await session.scalar(
                    text(
                        "SELECT EXISTS (SELECT 1 FROM audit.sanitized_events WHERE resource_id=:id AND event_type='EMPLOYEE_DEACTIVATED')"
                    ),
                    {"id": user.id},
                )

    asyncio.run(exercise())
