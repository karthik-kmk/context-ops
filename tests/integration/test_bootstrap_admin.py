"""Run against the empty disposable Flyway database before security fixtures are seeded."""

import os
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import psycopg
import pytest

from contextops import cli
from contextops.modules.identity.bootstrap_admin import (
    BootstrapDetails,
    BootstrapResult,
    bootstrap_admin,
)
from contextops.modules.identity.bootstrap_postgres import PostgresAdminBootstrap
from contextops.modules.identity.password_hashing import Argon2idPasswordHasher

PRIMARY = BootstrapDetails(
    "Bootstrap test", "bootstrap-probe-a", " Admin-A@Example.Invalid ", "Admin A"
)
SECONDARY = BootstrapDetails(
    "Bootstrap test", "bootstrap-probe-b", "admin-b@example.invalid", "Admin B"
)
PASSWORD = "  disposable bootstrap password  "


def test_bootstrap_atomicity_concurrency_and_privileges(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert os.environ["CONTEXTOPS_DATABASE_INTEGRATION"] == "1"

    def connect(role: str, secret: str) -> psycopg.Connection[psycopg.rows.TupleRow]:
        return psycopg.connect(
            host=os.environ["POSTGRES_HOST"],
            port=os.environ["POSTGRES_PORT"],
            dbname="contextops",
            user=role,
            password=os.environ[secret],
            connect_timeout=5,
            options="-c statement_timeout=10000",
        )

    def maintenance() -> psycopg.Connection[psycopg.rows.TupleRow]:
        return connect("contextops_maintenance", "CONTEXTOPS_MAINTENANCE_PASSWORD")

    def app() -> psycopg.Connection[psycopg.rows.TupleRow]:
        return connect("contextops_app", "CONTEXTOPS_APP_PASSWORD")

    hasher = Argon2idPasswordHasher()
    with (
        pytest.raises(psycopg.errors.StringDataRightTruncation),
        maintenance() as connection,
    ):
        connection.execute(
            "SELECT * FROM identity.bootstrap_admin(%s, %s, %s, %s, %s)",
            (
                "Rollback test",
                "bootstrap-probe-invalid",
                PRIMARY.admin_email,
                "x" * 151,
                hasher.hash(PASSWORD),
            ),
        )

    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        bootstrap_admin(
            PRIMARY, PASSWORD, hasher=hasher, store=PostgresAdminBootstrap(app)
        )

    barrier = Barrier(2, timeout=10)

    def attempt(details: BootstrapDetails) -> BootstrapResult | None:
        barrier.wait()
        return bootstrap_admin(
            details, PASSWORD, hasher=hasher, store=PostgresAdminBootstrap(maintenance)
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = tuple(executor.map(attempt, (PRIMARY, SECONDARY)))
    assert sum(result is not None for result in results) == 1
    winner, loser = (PRIMARY, SECONDARY) if results[0] else (SECONDARY, PRIMARY)
    result = results[0] or results[1]
    assert result is not None

    def stored_login(details: BootstrapDetails) -> psycopg.rows.TupleRow | None:
        with app() as connection:
            return connection.execute(
                "SELECT * FROM identity.lookup_login_user(%s, %s)",
                (details.tenant_slug, details.admin_email),
            ).fetchone()

    login = stored_login(winner)
    assert login is not None
    assert login[:3] == (result.tenant_id, result.user_id, "ADMIN")
    assert login[3].startswith("$argon2id$") and hasher.verify(PASSWORD, login[3])
    assert login[4:] == (False, None)
    assert stored_login(loser) is None
    with app() as connection:
        connection.execute(
            "SELECT set_config('app.tenant_id', %s, true), set_config('app.user_id', %s, true)",
            (str(result.tenant_id), str(result.user_id)),
        )
        assert connection.execute(
            "SELECT slug, status FROM identity.tenants"
        ).fetchall() == [(winner.tenant_slug, "ACTIVE")]
        assert connection.execute(
            "SELECT email, status FROM identity.users"
        ).fetchall() == [(winner.admin_email, "ACTIVE")]
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            connection.transaction(),
        ):
            connection.execute("SELECT password_hash FROM identity.users")

    monkeypatch.setattr(sys, "argv", ["contextops", "bootstrap-admin"])
    for details in (winner, loser):
        answers = iter(
            (
                details.tenant_name,
                details.tenant_slug,
                details.admin_email,
                details.admin_name,
            )
        )
        monkeypatch.setattr("builtins.input", lambda _, answers=answers: next(answers))
        monkeypatch.setattr(cli, "_hidden", lambda _: "different valid test password")
        assert cli.main() == 0
        assert (
            capsys.readouterr().out.strip()
            == "Already initialized. Existing account unchanged."
        )
    assert stored_login(winner) == login
    assert stored_login(loser) is None
