# Database layer

This package holds database setup and repositories. Direct local development and isolated demo data default to SQLite; the primary Docker Compose application uses PostgreSQL. Set `DATABASE_URL` to select PostgreSQL at runtime; PostgreSQL must already be migrated with Alembic. `PETCARE_DATABASE_BACKEND=sqlite` can explicitly keep an isolated SQLite instance when a shared `.env` also contains a PostgreSQL URL.

SQLite data is stored in `data/petcare.db` by default. Set `PETCARE_DATA_DIRECTORY` to change the data directory or `PETCARE_DATABASE_PATH` to select an explicit database file. The MCP client passes these settings to its short-lived child server process, which allows integration tests to use an isolated temporary database.

The SQLAlchemy Core repositories support both SQLite and PostgreSQL. Alembic
revisions `0001_core_pet_tables` through `0012_knowledge_chunk_metadata`
define the PostgreSQL schema; the latest revisions add durable, household-scoped
graph state and lifecycle records for safe retention cleanup. Run
`alembic upgrade head` before starting the application with `DATABASE_URL`.
PostgreSQL startup verifies the schema and synchronizes configured households and
API keys. Timestamp fields are timezone-aware in PostgreSQL and retain ISO text
storage in SQLite. Reminder due-row claims use row locks with `SKIP LOCKED` on
PostgreSQL so separate workers do not claim the same reminder.

Knowledge ingestion upserts each `(household_id, source_id)` and replaces its
chunks in the same transaction. The repository returns chunks only for the
requested household. Re-run the importer after editing a source to refresh it.
