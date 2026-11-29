"""Verify a committed active execution blocks a competing insert on disposable PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from time import monotonic, sleep
from uuid import UUID, uuid4

import psycopg
from psycopg.errors import UniqueViolation

TENANT = UUID(int=1)
USER = UUID(int=0x12)
ACTIVE_INDEX = "uq_executions_active_conversation"


def insert_execution(
    connection: psycopg.Connection, conversation: UUID, message: UUID
) -> UUID:
    execution = uuid4()
    connection.execute(
        """
        INSERT INTO agent.executions (
            id, tenant_id, user_id, conversation_id, input_message_id,
            llm_provider, llm_model, correlation_id
        ) VALUES (%s, %s, %s, %s, %s, 'fixture', 'fixture', gen_random_uuid())
        """,
        (execution, TENANT, USER, conversation, message),
    )
    return execution


def compete(
    conversation: UUID, message: UUID, backend_pid: Queue[int]
) -> tuple[str, str | None]:
    with psycopg.connect(connect_timeout=5, autocommit=True) as connection:
        try:
            with connection.transaction():
                connection.execute("SET LOCAL lock_timeout = '15s'")
                backend_pid.put(connection.info.backend_pid)
                insert_execution(connection, conversation, message)
        except UniqueViolation as error:
            return error.sqlstate, error.diag.constraint_name
    raise AssertionError("Competing active execution unexpectedly committed")


def main() -> None:
    conversation, first_message, competing_message = uuid4(), uuid4(), uuid4()
    backend_pid: Queue[int] = Queue()
    with psycopg.connect(connect_timeout=5, autocommit=True) as connection:
        try:
            with connection.transaction():
                connection.execute(
                    """
                    INSERT INTO agent.conversations (id, tenant_id, user_id, title, mode)
                    VALUES (%s, %s, %s, 'Concurrency fixture', 'AGENT')
                    """,
                    (conversation, TENANT, USER),
                )
                for sequence, message in enumerate(
                    (first_message, competing_message), start=1
                ):
                    connection.execute(
                        """
                        INSERT INTO agent.messages (
                            id, tenant_id, user_id, conversation_id, sequence_number, role, content, status
                        ) VALUES (%s, %s, %s, %s, %s, 'USER', 'fixture', 'COMPLETED')
                        """,
                        (message, TENANT, USER, conversation, sequence),
                    )

            with ThreadPoolExecutor(max_workers=1) as executor:
                with connection.transaction():
                    first = insert_execution(connection, conversation, first_message)
                    contender = executor.submit(
                        compete, conversation, competing_message, backend_pid
                    )
                    pid = backend_pid.get(timeout=5)
                    deadline = monotonic() + 5
                    # Observe the actual blocking PID before committing the first insert.
                    while monotonic() < deadline:
                        result = connection.execute(
                            "SELECT %s = ANY(pg_blocking_pids(%s))",
                            (connection.info.backend_pid, pid),
                        ).fetchone()
                        if result == (True,):
                            break
                        sleep(0.05)
                    else:
                        raise AssertionError(
                            "Competing insert did not wait on the first transaction"
                        )
                assert contender.result(timeout=5) == ("23505", ACTIVE_INDEX)

            with connection.transaction():
                connection.execute(
                    "UPDATE agent.executions SET status = 'COMPLETED' WHERE id = %s",
                    (first,),
                )
                insert_execution(connection, conversation, competing_message)
        finally:
            with connection.transaction():
                connection.execute(
                    "DELETE FROM agent.executions WHERE conversation_id = %s",
                    (conversation,),
                )
                connection.execute(
                    "DELETE FROM agent.messages WHERE conversation_id = %s",
                    (conversation,),
                )
                connection.execute(
                    "DELETE FROM agent.conversations WHERE id = %s", (conversation,)
                )
        assert connection.execute(
            "SELECT count(*) FROM agent.conversations WHERE id = %s", (conversation,)
        ).fetchone() == (0,)
    print(
        f"Observed lock wait, 23505 on {ACTIVE_INDEX} after commit, and retry after terminal state"
    )


if __name__ == "__main__":
    main()
