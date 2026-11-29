\set ON_ERROR_STOP on
\set VERBOSITY terse

BEGIN;

DO $$
DECLARE
    fixture_thread TEXT := gen_random_uuid()::text;
BEGIN
    IF (SELECT array_agg(v ORDER BY v) FROM checkpoints.checkpoint_migrations)
        IS DISTINCT FROM ARRAY(SELECT generate_series(0, 9)) THEN
        RAISE EXCEPTION 'Unexpected checkpoint migration bookkeeping';
    END IF;

    IF (SELECT count(*) FROM pg_indexes
        WHERE schemaname = 'checkpoints'
          AND (tablename, indexname) IN (
              ('checkpoints', 'checkpoints_thread_id_idx'),
              ('checkpoint_blobs', 'checkpoint_blobs_thread_id_idx'),
              ('checkpoint_writes', 'checkpoint_writes_thread_id_idx')
          )
          AND indexdef LIKE '%USING btree (thread_id)') <> 3 THEN
        RAISE EXCEPTION 'Missing upstream thread indexes';
    END IF;

    INSERT INTO checkpoints.checkpoints (thread_id, checkpoint_id, checkpoint)
    VALUES (fixture_thread, 'fixture', '{}'::jsonb);
    INSERT INTO checkpoints.checkpoint_blobs (thread_id, channel, version, type, blob)
    VALUES (fixture_thread, 'fixture', '1', 'empty', NULL);
    INSERT INTO checkpoints.checkpoint_writes (thread_id, checkpoint_id, task_id, idx, channel, blob)
    VALUES (fixture_thread, 'fixture', 'task', 0, 'fixture', decode('00', 'hex'));

    IF NOT EXISTS (
        SELECT 1 FROM checkpoints.checkpoints AS checkpoint
        JOIN checkpoints.checkpoint_writes AS write USING (thread_id, checkpoint_ns, checkpoint_id)
        JOIN checkpoints.checkpoint_blobs AS blob USING (thread_id, checkpoint_ns, channel)
        WHERE thread_id = fixture_thread AND checkpoint_ns = '' AND task_path = '' AND blob.blob IS NULL
            AND checkpoint.metadata = '{}'::jsonb
    ) THEN
        RAISE EXCEPTION 'Checkpoint rows or upstream defaults did not round trip';
    END IF;
END $$;

ROLLBACK;
