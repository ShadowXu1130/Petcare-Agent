# Backend

## Purpose

The backend provides API-key-protected pet profiles, care events, factual visit summaries, one-time and daily/weekly recurring reminders, and household-scoped knowledge ingestion and search. The chat flow clarifies missing care-event fields, checks for likely duplicates, and requires confirmation before saving. A separate read-only agent discovers allowlisted tools over MCP. Reminders store their IANA timezone and use a persistent server-side delivery worker with retry tracking and optional Web Push. Direct local development defaults to SQLite; the primary Compose deployment uses PostgreSQL and a separate reminder worker. Extraction defaults to a rule-based parser; a compatible model endpoint can be configured for extraction and tool selection. User accounts and production authentication remain planned.

## Planned layout

- `app/api/`: versioned HTTP endpoints and request/response contracts.
- `app/agent/`: explicit workflow state, routing, and agent nodes.
- `app/schemas/`: validated request/response schemas shared across layers.
- `app/core/`: configuration, logging, and shared security primitives.
- `app/db/`: database session, models, and household-scoped repositories.
- `app/retrieval/`: household-scoped knowledge ingestion, chunking, hybrid search, and citations.
- `app/services/`: application use cases and transaction boundaries.
- `app/tools/`: validated tools exposed to the agent.
- `app/workers/`: durable asynchronous jobs, initially reminders.
- `app/observability/`: run records, traces, and metrics.
- `migrations/`: versioned database schema changes.

## Implementation rules

- Treat the database as the source of truth; never report an unverified write as successful.
- Enforce household authorization in service/repository paths, not in model prompts.
- Keep state-changing tools typed, validated, idempotent where appropriate, and auditable.
- Keep the agent workflow bounded and make clarification an explicit outcome.
- Do not diagnose, prescribe, or modify veterinary instructions.

## Completion criteria

A backend feature should include its API/service behavior, persistence or mock boundary, failure handling, and relevant unit/integration coverage. Update the root README and affected package documentation when actual capabilities or setup commands change.

## Current local run

From the repository root, activate `.venv`, install `requirements.txt`, then run `python -m uvicorn backend.app.main:app --reload`. The local SQLite file is created at `data/petcare.db` on startup. The API runs the reminder worker in-process by default. For independent scheduling, set `PETCARE_REMINDER_WORKER_MODE=external` and run `python -m backend.app.workers.reminder_worker` in a second process using the same environment and database.

## Single-instance container

The root `compose.yaml` runs PostgreSQL, a migrated API service, and a separate reminder worker. The API runs in external worker mode, so it does not start a second delivery loop. The isolated demo remains on SQLite.
