GRANT USAGE ON SCHEMA checkpoints TO contextops_checkpointer;
GRANT SELECT ON checkpoints.checkpoint_migrations TO contextops_checkpointer;
GRANT SELECT, INSERT ON checkpoints.checkpoint_blobs TO contextops_checkpointer;
GRANT SELECT, INSERT, UPDATE ON checkpoints.checkpoints, checkpoints.checkpoint_writes
    TO contextops_checkpointer;

-- The adapter opens a dedicated session only after authorizing the execution.
DO $$
DECLARE
    relation regclass;
BEGIN
    FOREACH relation IN ARRAY ARRAY[
        'checkpoints.checkpoints', 'checkpoints.checkpoint_blobs', 'checkpoints.checkpoint_writes'
    ]::regclass[] LOOP
        EXECUTE format(
            'CREATE POLICY execution_scope ON %s TO contextops_checkpointer
             USING (thread_id = nullif(current_setting(''app.execution_id'', true), ''''))
             WITH CHECK (thread_id = nullif(current_setting(''app.execution_id'', true), ''''))',
            relation
        );
    END LOOP;
END $$;
