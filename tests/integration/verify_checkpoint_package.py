"""Exercise the pinned saver against a disposable, already-migrated database."""

from datetime import UTC, datetime
from importlib.metadata import version
from uuid import uuid4

import psycopg
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.postgres.base import MIGRATIONS
from psycopg.rows import dict_row


def main() -> None:
    """Verify the upstream bookkeeping, write a checkpoint, and roll back."""
    assert version("langgraph-checkpoint-postgres") == "3.2.1"
    thread_id = str(uuid4())
    checkpoint_id = str(uuid4())
    config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}

    with psycopg.connect(
        autocommit=True,
        row_factory=dict_row,
        options="-c search_path=checkpoints,pg_catalog",
    ) as connection:
        with connection.transaction(force_rollback=True):
            applied = connection.execute(
                "SELECT v FROM checkpoint_migrations ORDER BY v"
            )
            assert [row["v"] for row in applied] == list(range(len(MIGRATIONS)))
            saver = PostgresSaver(connection)
            checkpoint = {
                "v": 4,
                "id": checkpoint_id,
                "ts": datetime.now(UTC).isoformat(),
                "channel_values": {"fixture": ["checkpoint value"]},
                "channel_versions": {"fixture": 1},
                "versions_seen": {},
            }
            saved = saver.put(config, checkpoint, {"source": "input"}, {"fixture": 1})
            saver.put_writes(saved, [("fixture", "pending value")], "fixture-task")
            restored = saver.get_tuple(saved)
            assert restored is not None
            assert restored.checkpoint["id"] == checkpoint_id
            assert restored.checkpoint["channel_values"] == checkpoint["channel_values"]
            assert restored.pending_writes == [
                ("fixture-task", "fixture", "pending value")
            ]
            assert connection.execute(
                "SELECT 1 FROM checkpoint_blobs WHERE thread_id = %s", (thread_id,)
            ).fetchone()

        assert (
            connection.execute(
                "SELECT 1 FROM checkpoints WHERE thread_id = %s", (thread_id,)
            ).fetchone()
            is None
        )

    print(
        "Pinned PostgresSaver checkpoint, blob, and pending write round trip passed and rolled back."
    )


if __name__ == "__main__":
    main()
