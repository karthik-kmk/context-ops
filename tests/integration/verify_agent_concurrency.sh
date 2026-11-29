#!/bin/sh
set -eu

query() {
    psql -X -U contextops_admin -d contextops -qAt -v ON_ERROR_STOP=1 "$@"
}

conversation=$(query -c 'SELECT gen_random_uuid()')
insert_execution="
INSERT INTO agent.executions (
    tenant_id, user_id, conversation_id, input_message_id, llm_provider, llm_model, correlation_id
) VALUES (
    gen_random_uuid(), gen_random_uuid(), '$conversation', gen_random_uuid(),
    'fixture', 'fixture', gen_random_uuid()
);"

# The index-only probe uses an uncommitted synthetic conversation key in both sessions.
# Locally disabling FK triggers lets it test index contention without committing fixtures.
query <<SQL &
BEGIN;
SET LOCAL session_replication_role = replica;
$insert_execution
SELECT pg_advisory_xact_lock(hashtextextended('$conversation', 0));
SELECT pg_sleep(6);
ROLLBACK;
SQL
holder=$!
trap 'wait "$holder" 2>/dev/null || true' EXIT

ready=false
for attempt in 1 2 3 4 5 6 7 8 9 10; do
    if [ "$(query -c "SELECT NOT pg_try_advisory_lock(hashtextextended('$conversation', 0))")" = t ]; then
        ready=true
        break
    fi
    sleep 0.1
done
[ "$ready" = true ] || { echo 'Concurrent execution holder did not become ready'; exit 1; }

if result=$(query -v VERBOSITY=sqlstate -c "
BEGIN;
SET LOCAL session_replication_role = replica;
SET LOCAL lock_timeout = '1s';
$insert_execution
ROLLBACK;" 2>&1); then
    echo 'Concurrent execution insert unexpectedly succeeded'
    exit 1
fi
case "$result" in
    *55P03*) echo 'Concurrent insert waited on the active execution index (55P03)' ;;
    *) echo 'Concurrent insert failed with an unexpected SQLSTATE'; exit 1 ;;
esac

wait "$holder"
trap - EXIT
query -c "BEGIN; SET LOCAL session_replication_role = replica; $insert_execution ROLLBACK;"
echo 'Insert succeeded after the holder rolled back and was rolled back in turn'
exit 0
