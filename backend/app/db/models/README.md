# Database models

This directory is reserved for SQLAlchemy models and shared persistence types. The current local SQLite schema is initialized in `backend/app/db/database.py`; SQLAlchemy models are not implemented yet.

The local schema currently includes households, API-key hashes, household-scoped pets and care events, conversation state, tool-call records, and household-scoped knowledge documents and chunks. Planned entities include users and memberships, reminders, and agent runs. Define ownership and retention behavior alongside each model; use constraints to reinforce invariants that application code also checks.
# PostgreSQL model foundation

`Base` and the `Household`, `Pet`, and `CareEvent` SQLAlchemy models define the
initial PostgreSQL schema. Alembic imports this metadata to support migration
autogeneration. The application currently continues to use the SQLite
repositories; do not treat these models as the active runtime persistence layer
until the repository migration is complete.
