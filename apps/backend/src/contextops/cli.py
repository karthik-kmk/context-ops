import argparse
import os
import warnings
from getpass import GetPassWarning, getpass

import psycopg
from argon2.exceptions import HashingError
from psycopg.rows import TupleRow

from contextops.modules.identity.bootstrap_admin import (
    BootstrapDetails,
    bootstrap_admin,
)
from contextops.modules.identity.bootstrap_postgres import PostgresAdminBootstrap
from contextops.modules.identity.password_hashing import Argon2idPasswordHasher
from contextops.modules.identity.password_policy import validate_password


def _hidden(prompt: str) -> str:
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        return getpass(prompt)


def _connect(password: str) -> psycopg.Connection[TupleRow]:
    return psycopg.connect(
        host=os.getenv("POSTGRES_HOST", "127.0.0.1"),
        port=os.getenv("POSTGRES_PORT", "5433"),
        dbname=os.getenv("POSTGRES_DB", "contextops"),
        user="contextops_maintenance",
        password=password,
        application_name="contextops-bootstrap",
        connect_timeout=5,
        options="-c statement_timeout=15000",
    )


def main() -> int:
    parser = argparse.ArgumentParser(prog="contextops")
    parser.add_subparsers(dest="command", required=True).add_parser(
        "bootstrap-admin", help="Initialize the first company and administrator"
    )
    parser.parse_args()

    try:
        details = BootstrapDetails(
            input("Company name: "),
            input("Company slug: "),
            input("Administrator email: "),
            input("Administrator name: "),
        )
        password = _hidden("Administrator password: ")
        validate_password(password)
        if password != _hidden("Confirm administrator password: "):
            raise ValueError("Passwords do not match.")
        maintenance_password = os.getenv("CONTEXTOPS_MAINTENANCE_PASSWORD") or _hidden(
            "Maintenance database password: "
        )
    except ValueError as error:
        parser.exit(2, f"{error}\n")
    except (EOFError, KeyboardInterrupt, GetPassWarning):
        parser.exit(2, "\nBootstrap cancelled or secure terminal input unavailable.\n")

    try:
        result = bootstrap_admin(
            details,
            password,
            hasher=Argon2idPasswordHasher(),
            store=PostgresAdminBootstrap(lambda: _connect(maintenance_password)),
        )
    except (psycopg.Error, HashingError, UnicodeError):
        parser.exit(
            1, "Bootstrap failed. Check maintenance database access and input.\n"
        )
    except KeyboardInterrupt:
        parser.exit(
            1,
            "\nBootstrap interrupted. Rerun to check whether initialization completed.\n",
        )

    if result is None:
        print("Already initialized. Existing account unchanged.")
    else:
        print("Company and administrator created.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
