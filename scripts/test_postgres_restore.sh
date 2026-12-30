#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
python_bin="${PETCARE_TEST_PYTHON:-.venv/bin/python}"
container="petcare-restore-test-$$"
dump=$(mktemp "${TMPDIR:-/tmp}/petcare-restore-test.XXXXXX")
trap 'docker stop "$container" >/dev/null 2>&1 || true; rm -f "$dump"' EXIT
docker run --rm -d --name "$container" -e POSTGRES_DB=pet_care_agent -e POSTGRES_USER=petcare -e POSTGRES_PASSWORD=petcare-disposable-only -p 127.0.0.1::5432 pgvector/pgvector:pg16 >/dev/null
for attempt in $(seq 1 30); do
    if docker exec "$container" pg_isready -h 127.0.0.1 -U petcare -d pet_care_agent >/dev/null 2>&1; then break; fi
    sleep 1
done
port=$(docker port "$container" 5432/tcp | awk -F: 'NR==1 {print $NF}')
export DATABASE_URL="postgresql+psycopg://petcare:petcare-disposable-only@127.0.0.1:$port/pet_care_agent"
"$python_bin" -m alembic upgrade 0013_agent_stream_replay
docker exec -i "$container" psql -v ON_ERROR_STOP=1 -U petcare -d pet_care_agent <<'SQL'
INSERT INTO households (id,name) VALUES ('restore-a','Restore A'),('restore-b','Restore B');
INSERT INTO household_api_keys (id,household_id,key_hash,created_at)
VALUES ('old-key','restore-a',repeat('a',64),now()),('other-key','restore-b',repeat('b',64),now());
INSERT INTO agent_memories (id,household_id,namespace,memory_key,content,tags_json,source,created_at,updated_at)
VALUES ('old-memory','restore-a','user','language','synthetic forgotten phrase','[]','fixture',now(),now()),
       ('other-memory','restore-b','user','language','synthetic retained phrase','[]','fixture',now(),now());
INSERT INTO agent_conversations (conversation_id,household_id,status,draft_json,original_message,external_work_at,updated_at)
VALUES ('old-action','restore-a','awaiting_confirmation','{}','synthetic action',now(),now());
INSERT INTO memory_suggestions (turn_id,household_id,status,result_json) VALUES ('old-action','restore-a','ready','{}');
INSERT INTO agent_stream_events (household_id,run_id,sequence,name,data_json,expires_at)
VALUES ('restore-a','old-run',1,'done','{}',now() + interval '1 hour');
INSERT INTO knowledge_documents
    (household_id,source_id,title,source_type,topic,trust_level,content,content_sha256,ingested_at)
VALUES ('restore-a','reference','Old fixture','owner_document','care','owner_document','Synthetic old reference',repeat('c',64),'2026-01-01'),
       ('restore-b','reference','Other fixture','owner_document','care','owner_document','Synthetic retained reference',repeat('d',64),'2026-01-01');
INSERT INTO knowledge_chunks (household_id,chunk_id,source_id,heading_path_json,text)
VALUES ('restore-a','old-chunk','reference','[]','Synthetic old reference');
SQL
docker exec "$container" pg_dump -U petcare -Fc pet_care_agent > "$dump"
docker exec -i "$container" psql -v ON_ERROR_STOP=1 -U petcare -d pet_care_agent <<'SQL'
UPDATE household_api_keys SET revoked_at=now() WHERE id='old-key';
DELETE FROM agent_memories WHERE id='old-memory';
INSERT INTO memory_tombstones (household_id,digest,content_length)
VALUES ('restore-a',encode(sha256(convert_to('synthetic forgotten phrase','UTF8')),'hex'),26);
INSERT INTO memory_settings (household_id,recall_enabled,suggestions_enabled) VALUES ('restore-a',false,false);
UPDATE knowledge_documents SET ingestion_status='quarantined' WHERE household_id='restore-a' AND source_id='reference';
SQL
docker exec "$container" createdb -U petcare petcare_restore_fixture
docker exec -i "$container" pg_restore --exit-on-error --single-transaction -U petcare -d petcare_restore_fixture < "$dump"
"$python_bin" -m alembic upgrade head
staged_admin_url="postgresql+psycopg://petcare:petcare-disposable-only@127.0.0.1:$port/petcare_restore_fixture"
DATABASE_URL="$staged_admin_url" "$python_bin" -m alembic upgrade head
docker exec -i "$container" psql -v ON_ERROR_STOP=1 -U petcare -d pet_care_agent <<'SQL'
CREATE ROLE restore_audit LOGIN PASSWORD 'disposable-restore-audit';
CREATE ROLE restore_apply LOGIN PASSWORD 'disposable-restore-apply';
GRANT USAGE ON SCHEMA public TO restore_audit;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO restore_audit;
SQL
docker exec -i "$container" psql -v ON_ERROR_STOP=1 -U petcare -d petcare_restore_fixture <<'SQL'
GRANT USAGE ON SCHEMA public TO restore_apply;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO restore_apply;
SQL
export PETCARE_RESTORE_SECURITY_SOURCE_URL="postgresql+psycopg://restore_audit:disposable-restore-audit@127.0.0.1:$port/pet_care_agent"
export PETCARE_RESTORE_STAGED_URL="postgresql+psycopg://restore_apply:disposable-restore-apply@127.0.0.1:$port/petcare_restore_fixture"
"$python_bin" -m scripts.reconcile_postgres_restore
docker exec "$container" psql -Atq -U petcare -d petcare_restore_fixture -c "SELECT count(*) FROM agent_memories WHERE id='old-memory'" | grep -qx 1
"$python_bin" -m scripts.reconcile_postgres_restore --apply
"$python_bin" -m scripts.reconcile_postgres_restore --apply
docker exec -i "$container" psql -v ON_ERROR_STOP=1 -U petcare -d petcare_restore_fixture <<'SQL'
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM household_api_keys WHERE id='old-key' AND revoked_at IS NOT NULL)
     OR NOT EXISTS (SELECT 1 FROM household_api_keys WHERE id='other-key' AND revoked_at IS NULL)
     OR EXISTS (SELECT 1 FROM agent_memories WHERE id='old-memory')
     OR NOT EXISTS (SELECT 1 FROM agent_memories WHERE id='other-memory')
     OR NOT EXISTS (SELECT 1 FROM memory_tombstones WHERE household_id='restore-a')
     OR NOT EXISTS (SELECT 1 FROM memory_settings WHERE household_id='restore-a' AND NOT recall_enabled)
     OR NOT EXISTS (SELECT 1 FROM agent_conversations WHERE conversation_id='old-action' AND status='cancelled' AND external_work_at IS NULL)
     OR NOT EXISTS (SELECT 1 FROM memory_suggestions WHERE turn_id='old-action' AND status='dismissed' AND result_json IS NULL)
     OR EXISTS (SELECT 1 FROM agent_stream_events WHERE run_id='old-run')
     OR EXISTS (SELECT 1 FROM knowledge_documents WHERE household_id='restore-a' AND source_id='reference')
     OR EXISTS (SELECT 1 FROM knowledge_chunks WHERE household_id='restore-a' AND chunk_id='old-chunk')
     OR NOT EXISTS (SELECT 1 FROM knowledge_documents WHERE household_id='restore-b' AND source_id='reference')
  THEN RAISE EXCEPTION 'Restore verification failed'; END IF;
END
$$;
SQL
PETCARE_RUN_POSTGRES_TESTS=1 PETCARE_DATABASE_BACKEND=postgresql PETCARE_REMINDER_WORKER_MODE=disabled \
    "$python_bin" -m unittest discover -s tests/postgres -p 'test_*.py'
