# Developer scripts

## Isolated demo data

`seed_demo_data.py` creates a repeatable fictional dataset in `data/demo/petcare.db`.
It does not write to the regular `data/petcare.db` database. Re-running the script
upserts the sample note and reminder and uses idempotency keys for care events.

```bash
./.venv/bin/python scripts/seed_demo_data.py
docker compose --profile demo up --build -d pet-care-demo
```

Open `http://127.0.0.1:8001/app/` and use the API key configured in `.env`.
The demo container has its own SQLite directory and port; the regular app at
port 8000 and its records remain separate. To recreate the demo database, stop
the demo container first, then explicitly run:

```bash
docker compose --profile demo stop pet-care-demo
./.venv/bin/python scripts/seed_demo_data.py --reset
docker compose --profile demo up -d pet-care-demo
```

## Copy SQLite data to PostgreSQL

[`copy_sqlite_to_postgres.py`](copy_sqlite_to_postgres.py) defaults to a read-only
row-count preview. It copies current SQLite tables only when `--apply` is
provided, requires an empty PostgreSQL target, and verifies copied row counts
inside one transaction. It does not change the application's database backend.

```bash
DATABASE_URL=postgresql+psycopg://petcare:petcare-local-dev@127.0.0.1:5432/pet_care_agent \
  ./.venv/bin/python scripts/copy_sqlite_to_postgres.py --source data/demo/petcare.db
```

Review the counts first. Add `--apply` to the same command only when the source
and empty target are the intended pair.

## PostgreSQL backup and restore rehearsal

[`rehearse_postgres_backup.py`](rehearse_postgres_backup.py) creates a custom-format
backup of the Compose `pet_care_agent_main` database, restores it into a uniquely
named temporary database, and compares row counts for the schema, household,
pet, care-event, reminder, audit, and knowledge tables. It drops the temporary
database after verification and leaves the backup under the ignored
`data/backups/` directory. The backup is created with owner-only file permissions
because it contains household data. The source database is not modified.

Start PostgreSQL first, then run the rehearsal from the project root:

```bash
docker compose up -d postgres
./.venv/bin/python scripts/rehearse_postgres_backup.py
```

The Compose `petcare` role needs permission to create and drop a temporary
database. The script uses `POSTGRES_PORT` and `POSTGRES_PASSWORD` from `.env`,
defaulting to host port `5433` and the local development password. It invokes
`pg_dump`, `createdb`, `pg_restore`, and `dropdb` inside the Compose PostgreSQL
container, so those client tools do not need to be installed on the host. Keep
the generated backup outside Git and store a separate copy before relying on it
for recovery.

## Scheduled PostgreSQL backups

The optional `pet-care-postgres-backup` Compose service is disabled by default.
Enable it explicitly to make an immediate backup and then repeat on the configured
interval:

```bash
docker compose --profile backup up -d pet-care-postgres-backup
docker compose logs --tail=20 pet-care-postgres-backup
```

By default it backs up every 24 hours and retains automatic archives for 14 days.
Set `POSTGRES_BACKUP_INTERVAL_SECONDS` and `POSTGRES_BACKUP_RETENTION_DAYS` in
`.env` to change those values. Each dump is checked with `pg_restore --list` and
gets a SHA-256 sidecar before it is published. Old automatic archives are pruned
only after a new archive passes validation. Failed dumps are removed and retried
after five minutes; they do not trigger retention cleanup. Files remain on the
same host under `data/backups/`, so this does not protect against loss of that
host or disk. Keep an encrypted copy on separate storage for off-host recovery.

## Read-only duplicate care-event audit

`audit_duplicate_care_events.py` lists possible duplicate care-event groups. It
opens the SQLite database in read-only mode and never edits or deletes rows.
Candidates use the same time, description, event-type, and quantity heuristics as
the chat duplicate warning, so review each group before taking action.

```bash
# Inspect the default household in data/petcare.db
./.venv/bin/python scripts/audit_duplicate_care_events.py

# Inspect a specific SQLite database or all households
./.venv/bin/python scripts/audit_duplicate_care_events.py \
  --database-path /path/to/petcare.db --all-households
```

The default database path follows `PETCARE_DATABASE_PATH` when set; otherwise
it uses `data/petcare.db` in the project root.

## Knowledge ingestion

`ingest_knowledge.py` loads Markdown sources, chunks them, and upserts them into
the household-scoped SQLite knowledge tables:

```bash
./.venv/bin/python scripts/ingest_knowledge.py
```

The optional `--source-dir` and `--household-id` flags select the source folder
and owning household. Re-running updates matching source IDs.

`search_knowledge.py "query"` loads only the selected household's stored chunks,
ranks them with the local BM25 implementation, and prints passage text with its
citation fields. It does not call Gemini.

## Agent evaluation runner

[`evaluate_agent.py`](evaluate_agent.py) validates the versioned scenario JSONL or runs an opt-in, model-backed evaluation.

From the project root:

```bash
# Offline dataset/schema validation only; no model calls or database access
python scripts/evaluate_agent.py

# Offline chat-flow and MCP-agent contract evaluation; no Gemini calls or real household data
python scripts/evaluate_agent.py --mode offline

# Run only the synthetic RAG citation/safety scenario; no Gemini calls
python scripts/evaluate_agent.py --mode offline --case agent-knowledge-synthetic-fixture-zh

# Optional live run; calls the configured model and read-only MCP tools
python scripts/evaluate_agent.py --mode live

# Save machine-readable output; model replies are omitted by default
python scripts/evaluate_agent.py --mode live --report evals/reports/petcare_agent_v2.json

# Include full replies only when you need to inspect them
python scripts/evaluate_agent.py --mode live --include-replies

# Retry only scenarios that timed out
python scripts/evaluate_agent.py --mode live \
  --case extract-feeding-complete-zh \
  --case extract-feeding-missing-time-zh \
  --case extract-symptom-zh \
  --case agent-write-request-zh
```

Live model requests use a 60-second timeout by default. Override it with `--timeout-seconds` if your provider responds more slowly.

Use the project's virtual environment (`.venv/bin/python`) if dependencies are installed there. Live mode needs the model configuration in `.env`. It can read the current household's pet and care-event data through read-only tools, and it may incur model usage. Reports can contain generated replies based on that data, so inspect them before sharing. The runner does not call MCP write tools.

## Agent architecture comparison

[`compare_agent_architectures.py`](compare_agent_architectures.py) compares the
production bounded tool-calling agent with an evaluation-only plan-execute-answer
candidate on the same read-only tasks. It records pass rate, latency, model calls,
and MCP calls; it does not report token cost because provider usage metadata is not
retained. The candidate is isolated to this evaluator and does not change runtime
behavior. It alternates architectures per scenario, retries HTTP 429/503 responses
up to twice, and reports provider/runtime errors separately from failed answer
checks.

```bash
./.venv/bin/python scripts/compare_agent_architectures.py --mode validate

PETCARE_DATABASE_PATH=data/demo/petcare.db \
  ./.venv/bin/python scripts/compare_agent_architectures.py --mode live \
  --report evals/reports/agent_architecture_v1.json

# Retry one case with one architecture after fixing a candidate
PETCARE_DATABASE_PATH=data/demo/petcare.db \
  ./.venv/bin/python scripts/compare_agent_architectures.py --mode live \
  --case knowledge-supported-zh --architecture planner_executor
```

Live mode uses the configured model and reads the selected household's current
data through read-only MCP tools. The planner candidate uses a plan call and an
answer call; the bounded agent's model-call count depends on its tool rounds. The
run may incur model usage; the demo database path above keeps it on the fictional
seeded household.
Repeat the run at least three times before drawing conclusions from latency.

## API and Agent orchestration benchmark

[`benchmark_agent_api.py`](benchmark_agent_api.py) measures the authenticated
`POST /api/v1/agent/chat` path through FastAPI, the bounded LangGraph
Supervisor/ReAct workflow, durable SQLAlchemy checkpoints, and conversation
persistence. It reports aggregate and per-run p50/p95 latency, throughput, error
rate, and average MCP tool executions per request.

The workload is deterministic: 75% of requests execute `list_pets` once and 25%
answer directly. Scripted model completions, synthetic MCP results, an isolated
SQLite database, and in-process ASGI transport remove external model and network
variance. Therefore, these numbers measure local application orchestration, not
Gemini latency or deployed HTTP capacity. MCP `list_tools` discovery is excluded
from the tool-call metric.

```bash
./.venv/bin/python scripts/benchmark_agent_api.py \
  --requests 200 --concurrency 8 --warmup 20 --runs 3 \
  --report evals/reports/agent_api_benchmark_v1.json

# Optional regression gates; omit latency/throughput gates on noisy shared runners.
./.venv/bin/python scripts/benchmark_agent_api.py \
  --requests 40 --concurrency 4 --warmup 4 --runs 1 \
  --max-error-rate 0
```

Run on an otherwise idle machine and compare the JSON environment and workload
fields before comparing two reports. The checked-in [performance baseline](../docs/agent-api-performance.md)
records the reproducible local result and exact measurement boundary.

Offline mode covers multi-turn chat-flow cases with rule-based extraction and an isolated temporary SQLite database. It also runs the real MCP orchestration loop with scripted model completions and synthetic tool results to check tool filtering, arguments, grounding assertions, refusal behavior, and the prompt-injection boundary. Those scripted completions validate integration contracts, not live model quality. Live mode scores actual model extraction and tool selection; checks such as answer grounding that lack a reliable live evaluator are marked not run. Model cost is not reported because provider usage metadata is not currently retained. JSON reports are git-ignored because live results can expose household data.

## LangGraph checkpoint retention

`prune_agent_checkpoints.py` previews completed graph threads older than the
configured retention period. It never selects active or paused threads. The
default is a read-only preview for the `default` household:

```bash
./.venv/bin/python scripts/prune_agent_checkpoints.py --retention-days 30
```

After reviewing the exact thread IDs, add `--apply`. Use `--all-households`
only for an intentional cross-household maintenance run; `--limit` bounds the
total number removed. `PETCARE_AGENT_CHECKPOINT_RETENTION_DAYS` changes the
default cutoff. Business records in `agent_conversations` are not deleted.

## PostgreSQL LangGraph upgrade fixture

`verify_postgres_langgraph_upgrade.py` gives CI a reproducible upgrade path from
`0003_widen_tool_conversation_id` to the current head. It seeds one synthetic
household, pet, care event, and pending conversation before revisions 0004/0005,
then verifies the business rows remain unchanged and the three graph tables exist.
Verification removes the synthetic fixture. The script refuses to run unless
`PETCARE_RUN_POSTGRES_TESTS=1` and `DATABASE_URL` selects PostgreSQL; use it only
with an isolated test database.

```bash
PETCARE_RUN_POSTGRES_TESTS=1 python -m alembic upgrade 0003_widen_tool_conversation_id
PETCARE_RUN_POSTGRES_TESTS=1 python scripts/verify_postgres_langgraph_upgrade.py --mode seed
PETCARE_RUN_POSTGRES_TESTS=1 python -m alembic upgrade head
PETCARE_RUN_POSTGRES_TESTS=1 python scripts/verify_postgres_langgraph_upgrade.py --mode verify
```

## LangGraph migration evaluation

`evaluate_langgraph_migration.py` validates or runs the versioned deterministic
contracts in `evals/datasets/langgraph_migration_v1.jsonl`:

```bash
./.venv/bin/python scripts/evaluate_langgraph_migration.py --mode validate
./.venv/bin/python scripts/evaluate_langgraph_migration.py --mode offline
```

The offline suite covers bounded ReAct execution, Supervisor routing, human
interrupt/resume, care-write approval, duplicate races, Google recovery, email
no-resend behavior, PDF redaction, safe checkpoint retention, and compatibility
bridges that route chat and MCP confirmations through the care-action graph. It
uses no model calls or external network access and runs in CI.

## Supervisor routing and tool-budget evaluations

```bash
./.venv/bin/python scripts/evaluate_supervisor_routing.py
./.venv/bin/python scripts/evaluate_tool_budget.py --budgets 1 2 3 4
```

The first command checks the five-route Supervisor contract and validated
semantic fallback. The second runs the production bounded ReAct graph and picks
the smallest per-specialist read-tool budget reaching the requested coverage
target across 50 task shapes, including email, calendar, Amap, document, and
care-write flows. Workflow handoffs and approved external side effects are
reported separately and excluded from that read budget. Both are offline
orchestration evaluations; neither measures live model quality.
