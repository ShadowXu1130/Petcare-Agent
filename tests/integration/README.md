# Integration tests

Place tests that exercise multiple components together here, such as API-to-database writes, migrations, retrieval, and reminder processing. Use an isolated test database or explicit test doubles; never point tests at real user data or production services.

Run the MCP workflow integration checks from the project root with:

```bash
./.venv/bin/python -m unittest discover -s tests/integration -p 'test_*.py'
```

The MCP care-event tests use a temporary SQLite database and synthetic households and pets.
The agent action graph tests exercise API preparation and resume, household isolation, idempotent resolution, and automatic attachment of pre-migration pending drafts against a temporary SQLite database. They also cover simulated calendar downloads, resumable Google failures, retry after missing SMTP configuration, redaction of PDF bytes from graph state, and the no-resend rule for unknown email delivery.
