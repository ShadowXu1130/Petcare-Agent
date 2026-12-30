# Tests

This directory is organized for unit, SQLite integration, PostgreSQL integration, and security tests.

Tests should use synthetic pet data and deterministic/mock model providers by default. Cover authorization boundaries, clarification before unsafe or underspecified writes, idempotency, persistence verification, retrieval citations, retries, and failure behavior as features are implemented.

- `unit/`: isolated domain, service, and workflow behavior.
- `integration/`: API/database/worker interactions.
- `postgres/`: repository and concurrency behavior against a migrated PostgreSQL database. CI creates an isolated PostgreSQL service for this suite.
- `security/`: access control, injection, and data exposure cases.

Run PostgreSQL checks locally only against a disposable database:

```bash
DATABASE_URL=postgresql+psycopg://petcare:petcare-test@127.0.0.1:5432/pet_care_agent \
PETCARE_RUN_POSTGRES_TESTS=1 \
./.venv/bin/alembic upgrade head

DATABASE_URL=postgresql+psycopg://petcare:petcare-test@127.0.0.1:5432/pet_care_agent \
PETCARE_RUN_POSTGRES_TESTS=1 \
PYTHONPATH=. ./.venv/bin/python -m unittest discover -s tests/postgres -p 'test_*.py' -v
```
