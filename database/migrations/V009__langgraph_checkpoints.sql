-- Final schema of langgraph-checkpoint-postgres 3.2.1, MIGRATIONS entries 0 through 9.
-- Source: https://github.com/langchain-ai/langgraph/blob/checkpointpostgres%3D%3D3.2.1/libs/checkpoint-postgres/langgraph/checkpoint/postgres/base.py
CREATE TABLE checkpoints.checkpoint_migrations (
    v INTEGER PRIMARY KEY
);

CREATE TABLE checkpoints.checkpoints (
    thread_id TEXT NOT NULL,
    checkpoint_ns TEXT NOT NULL DEFAULT '',
    checkpoint_id TEXT NOT NULL,
    parent_checkpoint_id TEXT,
    type TEXT,
    checkpoint JSONB NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}',
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
);

CREATE TABLE checkpoints.checkpoint_blobs (
    thread_id TEXT NOT NULL,
    checkpoint_ns TEXT NOT NULL DEFAULT '',
    channel TEXT NOT NULL,
    version TEXT NOT NULL,
    type TEXT NOT NULL,
    blob BYTEA,
    PRIMARY KEY (thread_id, checkpoint_ns, channel, version)
);

CREATE TABLE checkpoints.checkpoint_writes (
    thread_id TEXT NOT NULL,
    checkpoint_ns TEXT NOT NULL DEFAULT '',
    checkpoint_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    idx INTEGER NOT NULL,
    channel TEXT NOT NULL,
    type TEXT,
    blob BYTEA NOT NULL,
    task_path TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
);

-- The target tables are new and empty, so these can run in Flyway's DDL transaction.
CREATE INDEX checkpoints_thread_id_idx ON checkpoints.checkpoints (thread_id);
CREATE INDEX checkpoint_blobs_thread_id_idx ON checkpoints.checkpoint_blobs (thread_id);
CREATE INDEX checkpoint_writes_thread_id_idx ON checkpoints.checkpoint_writes (thread_id);

INSERT INTO checkpoints.checkpoint_migrations (v) SELECT generate_series(0, 9);
