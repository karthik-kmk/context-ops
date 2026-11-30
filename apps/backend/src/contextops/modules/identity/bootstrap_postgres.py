from collections.abc import Callable

from psycopg import Connection, IsolationLevel
from psycopg.rows import TupleRow

from .bootstrap_admin import BootstrapDetails, BootstrapResult


class PostgresAdminBootstrap:
    def __init__(self, connect: Callable[[], Connection[TupleRow]]) -> None:
        self._connect = connect

    def initialize(
        self, details: BootstrapDetails, *, password_hash: str
    ) -> BootstrapResult | None:
        with self._connect() as connection:
            connection.isolation_level = IsolationLevel.READ_COMMITTED
            row = connection.execute(
                "SELECT tenant_id, user_id FROM identity.bootstrap_admin(%s, %s, %s, %s, %s)",
                (
                    details.tenant_name,
                    details.tenant_slug,
                    details.admin_email,
                    details.admin_name,
                    password_hash,
                ),
            ).fetchone()
            return BootstrapResult(*row) if row is not None else None
