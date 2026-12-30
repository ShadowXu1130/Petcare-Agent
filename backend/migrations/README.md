# Database migrations

Alembic manages the new PostgreSQL schema. Revision 0001 creates the core
`households`, `pets`, and `care_events` tables; revision 0002 adds API keys,
reminders, conversation state, tool-call audit, and knowledge tables. The
revision 0003 widens `tool_call_records.conversation_id` for prefixed MCP IDs.
Revision 0004 adds durable LangGraph checkpoints and pending writes; revision
0005 adds lifecycle state used to retain active/paused work during cleanup;
revision 0006 adds explicit, household-scoped agent memory; revision 0007 adds
knowledge-ingestion review state and persistent chunk embeddings.
Docker Compose uses PostgreSQL; direct local development and the isolated demo
can still use SQLite.

For local schema work, start the isolated PostgreSQL service:

```bash
docker compose --profile postgres up -d postgres
```

Export the local connection string once (use the same password configured in `.env`),
then apply and inspect the revision:

```bash
export DATABASE_URL=postgresql+psycopg://petcare:petcare-local-dev@127.0.0.1:5432/pet_care_agent
./.venv/bin/alembic upgrade head
./.venv/bin/alembic current
```

To remove this local schema, use `./.venv/bin/alembic downgrade base`; this
drops all tables created by the revisions. Do not run that downgrade against
data you need to keep.

Create a migration for every schema change; review generated SQL and include
upgrade and downgrade behavior when feasible. Do not edit an already-applied
migration to change production history. Update model and database documentation
when schema semantics change.

## Copying SQLite data

The SQLite-to-PostgreSQL copy tool is read-only unless `--apply` is supplied. It
requires all Alembic tables to exist and the PostgreSQL target to be empty. It
preserves IDs, copies all current application tables in foreign-key order, and
verifies row counts in the same transaction.

```bash
DATABASE_URL=postgresql+psycopg://petcare:petcare-local-dev@127.0.0.1:5432/pet_care_agent \
  ./.venv/bin/python scripts/copy_sqlite_to_postgres.py --source data/demo/petcare.db

DATABASE_URL=postgresql+psycopg://petcare:petcare-local-dev@127.0.0.1:5432/pet_care_agent \
  ./.venv/bin/python scripts/copy_sqlite_to_postgres.py --source data/demo/petcare.db --apply
```

This only transfers data; the application continues using SQLite.

## LangGraph rollout from revision 0003

The current Compose database may still be at `0003_widen_tool_conversation_id`.
Revisions 0004 and 0005 only add the three graph tables and do not rewrite pet,
care-event, reminder, knowledge, audit, or conversation rows. CI rehearses this
exact upgrade with synthetic pre-migration business data.

Before changing the running database:

1. Run `./.venv/bin/python scripts/rehearse_postgres_backup.py` and retain the
   verified dump somewhere other than the database host.
2. Confirm the new image passes CI and that `python -m alembic heads` reports
   only `0007_retrieval_hardening`.
3. Stop API and reminder-worker write traffic while leaving PostgreSQL running.
4. Inspect the starting revision, then apply the migration with the same
   `DATABASE_URL` used by the deployment:

   ```bash
   python -m alembic current
   python -m alembic upgrade head
   python -m alembic current
   python -m alembic check
   ```

5. Start the new API and worker image. Require HTTP 200 from `/health`, a healthy
   reminder-worker heartbeat, and successful creation/resolution of a synthetic
   care draft in a dedicated test household before restoring normal traffic.

The Compose migration service runs `python -m alembic upgrade head` before the
API and worker dependencies become ready. Do not run old and new application
versions concurrently across this schema boundary.

### Rollback boundary

If the new application has not accepted traffic, stop it, restore the previous
application image, and downgrade to `0003_widen_tool_conversation_id` only after
confirming no graph workflow was created. Downgrading removes all three graph
tables.

After the new application has accepted traffic, first inspect lifecycle counts:

```sql
SELECT status, count(*) FROM agent_graph_threads GROUP BY status;
```

Do not downgrade while any thread is `active` or `paused`; that would discard a
resumable approval or handoff. Prefer a forward application fix. Restoring the
pre-deployment backup is a coordinated disaster-recovery action because it also
removes every business write made after that backup.
