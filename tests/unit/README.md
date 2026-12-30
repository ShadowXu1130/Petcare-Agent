# Unit tests

Place fast, isolated tests for validators, services, agent state transitions, and utility code here. Keep tests deterministic and avoid network or paid model calls. Fixtures should use synthetic data and assert both returned outcomes and prohibited side effects.

Run unit tests from the project root with:

```bash
./.venv/bin/python -m unittest discover -s tests/unit -p 'test_*.py' -v
```

The MCP tool-selection tests use fake model responses and do not make provider calls.
`test_agent_checkpoint.py` covers household-scoped checkpoint round trips, safe retention, multi-superstep persistence, and terminal cleanup after a read-only graph failure.
`test_care_action_graph.py` checks the durable approval interrupt, household isolation, idempotent approve/reject retries, conflict handling, result verification, and the second approval required when a duplicate appears after preparation.
`test_migration_contracts.py` keeps every Alembic revision identifier unique and within the PostgreSQL `alembic_version.version_num` 32-character limit.
`test_reminder_worker_monitoring.py` covers heartbeat health states, worker poll and delivery counters, retry logs, sensitive-value redaction, bounded poll-error backoff, failure reset after a successful poll, and standalone-worker exit after repeated failures without network access.
