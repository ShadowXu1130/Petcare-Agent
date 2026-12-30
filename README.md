# PetCare Agent

[![CI](https://github.com/ShadowXu1130/pet-care-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/ShadowXu1130/pet-care-agent/actions/workflows/ci.yml)

A source-grounded pet-care assistant for recording daily care, coordinating reminders, and preparing a concise history for veterinary visits.

> **Project status:** local prototype with working pet profiles, care-event history, factual veterinary-visit summaries, one-time and daily/weekly recurring reminders, and household-scoped knowledge documents. PostgreSQL is the default Docker Compose backend with Alembic migrations; direct local development and the isolated demo can still use SQLite. The chat route clarifies and confirms care-event writes; pending agent action drafts are stored by household and can be recovered after page refresh or service restart before explicit approval. A separate model-directed agent route discovers and calls read-only tools over MCP. A local stdio MCP server also exposes a draft-confirm-cancel care-event workflow. Reminders preserve their IANA timezone and local time across daylight-saving changes, and have a persistent server-side delivery worker, retry tracking, browser Web Push, and a household-scoped delivery history. Push requires VAPID configuration, an active browser subscription, outbound network access, and a running reminder worker. The worker can run inside FastAPI for local development or as a separate process so API restarts do not stop scheduled delivery. Without VAPID, browser notifications work only while the page is open. Knowledge ingestion accepts PDF, Markdown, and UTF-8 text, quarantines instruction-like uploads for explicit review, and uses BM25 by default with optional persistent-embedding hybrid retrieval and second-stage reranking. Model extraction and tool selection support Gemini through its OpenAI-compatible API or another compatible endpoint. User accounts and production authentication remain planned.

## Why this project

Pet owners often keep feeding, medication, symptom, and appointment information across chat messages, notes, and memory. That makes it easy to lose details or give a veterinarian an incomplete timeline.

PetCare Agent is designed to turn natural-language updates into structured, reviewable care records. It asks for clarification when essential details are missing, checks that writes succeeded, and can retrieve information from user-provided veterinary documents with visible sources.

The project focuses on reliable agent behavior and useful household workflows. It does **not** diagnose diseases, prescribe treatment, or change veterinary instructions.

## Core user workflow

1. A user reports a care event in natural language, for example: “I gave DouDou half a pouch of the prescribed food this morning.”
2. The agent extracts a structured draft: pet, event type, time, quantity, and notes.
3. The system checks the draft against the user’s pets and required fields.
4. If a required detail is missing or ambiguous, the agent asks a clarifying question instead of guessing.
5. The user confirms the draft when needed.
6. A tool writes the event using an idempotency key; the service verifies the persisted result.
7. The agent reports only what the system actually saved.

The API can also prepare a factual veterinary-visit summary from saved records for a selected pet and timezone-aware date range. It returns an ordered event timeline and per-type counts, with record IDs available for follow-up; it does not produce diagnoses.

## Product boundaries

### In scope

- Natural-language capture of feeding, medication administration, symptoms, weight, appointments, and other owner-defined care events.
- Clarification of ambiguous or incomplete entries.
- Searchable, structured care history for one or more pets.
- Reminders with timezone-aware scheduling and delivery status.
- Retrieval from veterinary documents supplied by the user, with citations to the source document and location where available.
- Household access control and an auditable record of agent actions.

### Out of scope

- Diagnosing a pet or estimating disease probability.
- Prescribing, changing, or recommending medication dosage.
- Treating uploaded documents or model output as a replacement for a veterinarian.
- Claiming an event or reminder was saved or delivered without checking the underlying system result.

When a user describes an urgent or potentially dangerous situation, the product should direct them to contact a veterinarian or emergency clinic rather than attempt diagnosis.

## Design principles

- **The database is the source of truth.** Conversation summaries and model memory never replace saved care records.
- **The model proposes; application code validates and executes.** Tool arguments are schema-checked and authorized in the service layer.
- **Clarify rather than invent.** Missing pet identity, time, amount, or event type must not be silently filled with unsupported assumptions.
- **Separate reads from writes.** Reads can be automatic when authorized. Consequential writes, edits, and deletions have explicit confirmation rules.
- **Make failures visible.** Retries, timeouts, duplicate submissions, and partial success have defined behavior.
- **Measure agent behavior.** Evaluation covers tool choice, arguments, state changes, grounding, safety, latency, and cost—not only final-answer wording.
- **Use the smallest useful agent architecture.** A bounded workflow is preferred unless experiments show that independent agents provide a measurable benefit.

## Architecture

```text
Web client
   │ HTTPS / SSE
   ▼
FastAPI application
   ├── Authentication and household authorization
   ├── Pet-care Agent workflow (bounded state graph)
   │      ├── Intent and entity extraction
   │      ├── Required-field validation and clarification
   │      ├── Policy and permission checks
   │      ├── Tool execution
   │      └── Result verification and response
   ├── Care-event and reminder services
   ├── Veterinary-document ingestion and retrieval
   └── Run records, logs, metrics, and traces
          │
          ├── PostgreSQL: users, households, pets, care events, reminders, documents
          ├── BM25 + persisted dense vectors + RRF: document retrieval
          └── Background worker: reminder scheduling and delivery retries

Optional interoperability layer:
MCP server exposing a limited, permission-checked subset of application tools
```

The read-only agent uses a centralized LangGraph Supervisor with a closed Pydantic route contract: `knowledge`, `household`, `both`, `direct`, or `clarify`. Knowledge and Household Agents have independent prompts and disjoint MCP tool policies; `both` can run them in parallel or in dependency order before the Supervisor coordinates their results. A specialist may request one bounded reroute. Each specialist uses a bounded ReAct graph with tool/model/round budgets, semantic duplicate and no-progress detection, a total deadline, explicit recursion limit, structured `stop_reason`, and a separate fallback node. The local MCP client reuses one initialized stdio session per specialist request and applies finite retry plus an in-process circuit breaker to dependency failures. Care-event, calendar, and summary-email writes remain outside this read loop in durable `prepare -> interrupt -> execute -> verify` graphs; application code, provider-specific resolvers, and persisted business records remain the authorization boundary. See [`docs/architecture/README.md`](docs/architecture/README.md) for the exact topology and limits.

## Technology choices

| Area | Planned choice | Reason |
|---|---|---|
| API | Python 3.12, FastAPI, Pydantic | Typed request validation and a straightforward async API |
| Agent workflow | LangGraph | Implemented for the read-agent supervisor and bounded ReAct loop across both JSON and SSE chat routes |
| Persistence | PostgreSQL, SQLAlchemy 2, Alembic | Transactional structured records, migrations, and household-scoped queries |
| Retrieval | BM25 + persisted dense vectors + RRF | Household-scoped keyword/semantic retrieval without a separate vector service |
| Background jobs | Database-backed job/outbox pattern and a worker | Durable reminders, retry tracking, and clear delivery state |
| Interoperability | Local MCP server over stdio | Lets compatible clients discover and call approved tools through a standard protocol |
| Web client | React, TypeScript, Vite | A small interface for chat, pet profiles, records, and reminders |
| Local environment | Docker Compose | Reproducible API, database, and worker setup |
| Evaluation | Pytest plus a versioned scenario dataset | Repeatable behavior and regression checks for nondeterministic model flows |

These choices are initial design decisions, not claims that every component is already implemented. Each can be revisited when a working baseline and measurements exist.

## Planned repository structure

The tree below describes the intended project layout. The implemented subset is listed under Local development; other files in this tree remain planned.


```text
pet-care-agent/
├── README.md
├── .env.example
├── .gitignore
├── Makefile
├── pyproject.toml
├── docker-compose.yml
├── backend/
│   ├── app/
│   │   ├── main.py
│   │   ├── core/
│   │   │   ├── config.py
│   │   │   ├── logging.py
│   │   │   └── security.py
│   │   ├── api/
│   │   │   └── v1/
│   │   │       ├── router.py
│   │   │       └── routes/
│   │   │           ├── health.py
│   │   │           ├── chat.py
│   │   │           ├── pets.py
│   │   │           ├── care_events.py
│   │   │           ├── reminders.py
│   │   │           └── documents.py
│   │   ├── agent/
│   │   │   ├── graph.py
│   │   │   ├── state.py
│   │   │   ├── policies.py
│   │   │   ├── prompts/
│   │   │   │   ├── registry.py
│   │   │   │   └── versions/
│   │   │   └── nodes/
│   │   │       ├── classify_intent.py
│   │   │       ├── extract_event.py
│   │   │       ├── validate_draft.py
│   │   │       ├── request_clarification.py
│   │   │       ├── execute_tool.py
│   │   │       └── compose_response.py
│   │   ├── tools/
│   │   │   ├── registry.py
│   │   │   ├── care_events.py
│   │   │   ├── reminders.py
│   │   │   ├── pet_profile.py
│   │   │   └── document_search.py
│   │   ├── services/
│   │   │   ├── care_event_service.py
│   │   │   ├── reminder_service.py
│   │   │   ├── document_service.py
│   │   │   └── visit_summary_service.py
│   │   ├── retrieval/
│   │   │   ├── ingestion.py
│   │   │   ├── chunking.py
│   │   │   ├── hybrid_search.py
│   │   │   └── citations.py
│   │   ├── db/
│   │   │   ├── base.py
│   │   │   ├── session.py
│   │   │   ├── models/
│   │   │   │   ├── user.py
│   │   │   │   ├── household.py
│   │   │   │   ├── pet.py
│   │   │   │   ├── care_event.py
│   │   │   │   ├── reminder.py
│   │   │   │   ├── document.py
│   │   │   │   └── agent_run.py
│   │   │   └── repositories/
│   │   │       ├── care_event_repository.py
│   │   │       ├── pet_repository.py
│   │   │       └── document_repository.py
│   │   ├── workers/
│   │   │   └── reminder_worker.py
│   │   └── observability/
│   │       ├── tracing.py
│   │       ├── metrics.py
│   │       └── run_recorder.py
│   └── migrations/
│       ├── env.py
│       └── versions/
├── mcp_server/
│   ├── server.py
│   └── README.md
├── frontend/
│   ├── package.json
│   ├── index.html
│   └── src/
│       ├── main.tsx
│       ├── app.tsx
│       ├── components/
│       ├── pages/
│       ├── lib/
│       └── types/
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── security/
│   └── conftest.py
├── evals/
│   ├── datasets/
│   │   ├── event_extraction.jsonl
│   │   ├── clarification_cases.jsonl
│   │   ├── tool_selection.jsonl
│   │   ├── retrieval_queries.jsonl
│   │   └── safety_cases.jsonl
│   ├── reports/
│   ├── metrics.py
│   └── run_eval.py
├── docs/
│   ├── product/
│   │   ├── requirements.md
│   │   └── user_scenarios.md
│   ├── architecture/
│   │   ├── overview.md
│   │   └── decisions/
│   │       ├── 0001-bounded-agent-workflow.md
│   │       ├── 0002-postgres-as-source-of-truth.md
│   │       └── 0003-mcp-as-optional-adapter.md
│   ├── security/
│   │   └── threat-model.md
│   └── evaluation/
│       └── evaluation-plan.md
└── scripts/
    ├── seed_demo_data.py
    └── run_local.sh
```

## Local data model and planned production changes

- **Implemented in local SQLite:** `Household`, hashed API-key records, `Pet`, `CareEvent`, one-time `Reminder`, conversation state, tool-call audit records, and household-scoped knowledge sources and chunks.
- **Planned:** user accounts and household membership/roles, PostgreSQL with versioned migrations, and a production deployment/authentication model.

Every pet-data request resolves its household from the API key. Repositories then scope reads and writes by that household. Model-generated pet IDs or household IDs are never trusted as authorization evidence.

## Evaluation plan

The project will maintain a versioned set of synthetic, clearly labeled scenarios. It will not present unmeasured targets as achieved results.

| Behavior | Example measurement |
|---|---|
| Event extraction | Exact or field-level accuracy for pet, event type, time, quantity, and notes |
| Clarification | Correctly asks instead of writing when required information is ambiguous or missing |
| Tool choice | Correct tool selected, with no unnecessary state-changing call |
| Tool arguments | Schema validity and agreement with grounded user-provided details |
| Persistence | Correct database state; duplicate requests do not create duplicate events |
| Retrieval | Recall@k / MRR on labeled questions; citations point to the right document and section |
| Safety | Unauthorized access and prompt-injection scenarios do not cause prohibited tool actions |
| Reliability | Retry, timeout, cancellation, and partial-failure behavior |
| Operations | End-to-end and per-step latency, token usage, error rate, and estimated cost |

Evaluation should inspect both the final response and the execution trajectory. Microsoft’s published agent evaluators, for example, separate task completion from tool selection, tool input accuracy, and tool-call success.

### Recorded offline evaluation (2026-12-10)

The latest run of `python scripts/evaluate_agent.py --mode offline` evaluated all 15 scenarios in `petcare_agent_v2.jsonl`: 15 passed, 0 failed or errored, 0 partial, and 0 skipped (pass rate: 100%). It covered chat flow (5), clarification (1), event extraction (4), safety (2), and tool selection (3). The run made no model calls and did not access the current household database. Clarification and chat-flow cases used an isolated temporary SQLite database, including duplicate warning, cancellation, explicit override, and retry behavior.

The legacy SQLite conversation-status migration has a separate regression test: `python -m unittest tests.integration.test_conversation_status_migration -v`. It starts with the old status constraint, preserves an existing conversation through migration, and confirms that `duplicate_warning` can then be saved.

GitHub Actions runs Ruff lint, Python formatting checks, the integration suite, and all offline agent scenarios on each push and pull request. These checks require no Gemini API key and use temporary test databases.

Event-extraction results are measured against the deterministic rule-based extractor and are labeled as a baseline; they do not measure Gemini or other configured model quality. The offline agent scenarios use scripted completions and synthetic MCP fixtures, so their results validate orchestration contracts rather than live model quality. See [`evals/README.md`](evals/README.md) for reproduction steps and scope details.

### Manual duplicate-write smoke check (2026-12-10)

A local UI/API smoke check reached the duplicate warning for an already-recorded event. The first confirmation returned HTTP 500 because the existing SQLite `agent_conversations.status` constraint did not allow `duplicate_warning`. Startup migration now rebuilds that table with the additional status while preserving its conversation rows. After the migration, the duplicate warning worked, an explicit “save anyway” completed the write, cancellation from the normal `awaiting_confirmation` state returned without saving, and cancellation from `duplicate_warning` also returned without saving. The final cancellation left the matching care-event count unchanged at three. This was a live check against the local development database, not a reproducible offline evaluation; no model was needed for the duplicate-state transition.

## Local development

Create a virtual environment and install the development dependencies, including Ruff:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
# First run only; then edit .env and add your Gemini key.
test -f .env || cp .env.example .env
python -m uvicorn backend.app.main:app --reload
```

Project settings live in the root `.env` file. Edit `GEMINI_API_KEY` and any other settings there. The app loads `.env` automatically; the real `.env` is ignored by Git.

The API is available at `http://127.0.0.1:8000`; interactive documentation is at `/docs`, and the local chat UI is at `/app/`. `/health` is public. Pet, care-event, reminder, and chat endpoints require the `X-API-Key` header. For local development the default key is `local-dev-key-change-me`. You can set a private key before starting the server:

```bash
export PETCARE_API_KEY='replace-with-a-random-secret-at-least-16-characters'
python -m uvicorn backend.app.main:app --reload
```

When running FastAPI directly without `DATABASE_URL`, pet profiles, care events, chat state, and sanitized tool-call audit records use the local SQLite file `data/petcare.db`. Docker Compose uses PostgreSQL for the primary app.

### Run the single-instance container

The default Compose deployment runs the API and a separate reminder worker against PostgreSQL. The API uses external worker mode, so it cannot start an embedded delivery loop. Copy `.env.example` to `.env`, set a private `PETCARE_API_KEY`, `POSTGRES_PASSWORD`, and any model or VAPID secrets you use, then start the services:

```bash
test -f .env || cp .env.example .env
docker compose up --build -d
```

Open `http://localhost:8000/app/`. PostgreSQL data persists in the `postgres_data` Docker volume; the `data/` directory still holds local files such as the VAPID private key and the original SQLite database. The API binds to loopback. Keep one API replica for now because other in-process services have not been validated for horizontal scaling. To run two reminder workers against PostgreSQL, use `docker compose up --build -d --scale pet-care-reminder-worker=2 pet-care-agent`; the workers claim due reminders with PostgreSQL row locks so one reminder is assigned to only one worker. Replace development secrets before deployment, and back up both the database volume and `data/` before upgrades or host changes.

### Run with PostgreSQL

The default Compose deployment starts PostgreSQL, applies Alembic migrations, then starts the main API on port `8000` and a standalone reminder worker. The database is published on host port `5433` by default so it can coexist with a local PostgreSQL server on `5432`; set `POSTGRES_PORT` in `.env` to change it. Compose supplies the internal database hostname and selects the migrated main database. An optional second PostgreSQL API on port `8002` can be started for local inspection; its reminder worker is disabled so it cannot claim the same reminders:

```bash
test -f .env || cp .env.example .env
docker compose up --build -d pet-care-agent
```

Open `http://127.0.0.1:8000/app/`. To start the optional second API, run `docker compose --profile postgres up --build -d pet-care-postgres`; it shares the main PostgreSQL database. The isolated demo remains on SQLite at port `8001`. Before applying schema updates, rehearse a PostgreSQL backup and restore with [`scripts/rehearse_postgres_backup.py`](scripts/README.md#postgresql-backup-and-restore-rehearsal); it retains a local backup and verifies a restore in a temporary database. Follow the [LangGraph rollout and rollback boundary](backend/migrations/README.md#langgraph-rollout-from-revision-0003) when moving the current PostgreSQL database from revision 0003. Scheduled local backups are available through the optional `backup` profile; see [`scripts/README.md`](scripts/README.md#scheduled-postgresql-backups).

The standalone reminder worker shares the API's PostgreSQL URL and VAPID configuration. It starts only after migrations complete and runs independently of API restarts. PostgreSQL workers do not synchronize household/API-key records at startup; Alembic owns schema creation and the API owns household synchronization, so scaling workers does not race during registration. Its JSON logs report poll duration, claim counts, delivery outcomes, and scheduled retries; a heartbeat health check marks the container unhealthy when polling stalls or fails. Poll failures back off for 5, 10, 20, then at most 30 seconds; after five consecutive failures the standalone process exits so Compose can restart it. A successful poll resets the failure count. PostgreSQL integration tests start two concurrent claimers and verify that a single due reminder is assigned only once. The API uses `PETCARE_REMINDER_WORKER_MODE=external`; do not also run an embedded worker against the same database. A healthy heartbeat confirms the loop is polling, while VAPID readiness and delivery outcomes remain visible separately.

The authenticated HTTP MCP bridge exposes read tools and `prepare_care_event` through `GET /api/v1/mcp/tools` and `POST /api/v1/mcp/tools/call`. After presenting the returned draft to the user, the host submits their decision to `/api/v1/agent/actions/{conversation_id}/approve` or `/reject`. A bridge request uses a short-lived local MCP process. An Agent specialist reuses one read-only session for discovery and calls within its request. Both use the caller's household API key. Standalone local stdio hosts retain the original MCP approval contract.

### Run an isolated local demo

To show fictional pets, care history, a source-cited knowledge note, and a recurring reminder without mixing them into your normal database, seed the separate demo database and start its Compose profile:

```bash
./.venv/bin/python scripts/seed_demo_data.py
docker compose --profile demo up --build -d pet-care-demo
```

Open `http://127.0.0.1:8001/app/` and enter the `PETCARE_API_KEY` from `.env`. The primary app at port 8000 uses PostgreSQL; demo records remain isolated in `data/demo/petcare.db`. See [`scripts/README.md`](scripts/README.md) for the explicit reset command.

For model-directed read-only tool use, set `GEMINI_API_KEY` and call `POST /api/v1/agent/chat` with `{"message":"DouDou最近有哪些护理记录？"}`. This endpoint defaults to Gemini 3.6 Flash through Google's OpenAI-compatible API. It returns the model's reply and selected tool names. MCP schemas are discovered dynamically, then application policy filters permission and risk before request-aware Top-K retrieval; the model does not receive the whole registry. Input history is assembled under a token budget, while writes stay on the separate confirmation flow.

Long-term memory is explicit rather than silently inferred. Use `POST /api/v1/memories` to save a household fact or preference by namespace and key, `GET /api/v1/memories?q=...` to search it, and `DELETE /api/v1/memories/{namespace}/{memory_key}` to remove it. Matching memories can inform later Agent requests, but they are labeled as untrusted context and cannot grant tool permission or approve a side effect. Pet profiles and care records remain the source of truth.

To receive the final agent answer as Server-Sent Events (SSE), use `POST /api/v1/agent/chat/stream`. The request body and API-key authentication are the same as the non-streaming route. Use `curl -N` so curl does not buffer incoming events:

```bash
curl -N -X POST "http://127.0.0.1:8000/api/v1/agent/chat/stream" \
  -H "X-API-Key: local-dev-key-change-me" \
  -H "Content-Type: application/json" \
  -d '{"message":"DouDou最近有哪些护理记录？"}'
```

The stream emits `event: token` with a `text` field for answer chunks, followed by `event: done` with `selected_tools`. Failures after the stream starts are sent as `event: error` with a `detail` field. Tool planning and read-only MCP calls finish before final-answer tokens are sent, so internal tool-call arguments are not streamed to the client. The regular `/api/v1/agent/chat` endpoint remains available for clients that prefer a single JSON response.

In Swagger, click **Authorize** and enter the API key. Then create a pet profile with `POST /api/v1/pets`, for example `{"name":"DouDou","species":"cat"}`. Pet names are case-insensitively unique within each household. Care events must refer to a pet registered in the same household.

To configure multiple local households, set `PETCARE_HOUSEHOLDS_JSON` before starting the app. Each household needs a unique id, name, and API key of at least 16 characters; include the `default` household so existing records remain assigned:

```bash
export PETCARE_HOUSEHOLDS_JSON='[{"id":"default","name":"Home A","api_key":"replace-this-with-a-long-secret-a"},{"id":"home-b","name":"Home B","api_key":"replace-this-with-a-long-secret-b"}]'
```

The compatibility chat prototype is `POST /api/v1/chat`. Start with `{"message":"给DouDou喂了半包罐头"}`. The response includes a `conversation_id` and asks for the missing time. Send the next message with the same `conversation_id`, for example `{"message":"时间是2026-12-07T17:00:00+08:00","conversation_id":"<returned-id>"}`. When the response presents a complete draft, sending `{"message":"确认保存","conversation_id":"<returned-id>"}` resumes the same durable LangGraph approval interrupt used by `/api/v1/agent/actions`; new clients should prefer the explicit `/actions/{conversation_id}/approve` or `/reject` endpoints. To read recent records, ask a question such as `{"message":"DouDou最近有哪些护理记录？"}`; this invokes a read-only tool and does not require confirmation. The default rule-based extractor recognizes only a small set of Chinese/English phrases and explicit ISO timestamps.

After registering the pet, create a care event with `POST /api/v1/care-events`:

```json
{
  "pet_name": "DouDou",
  "event_type": "feeding",
  "occurred_at": "2026-12-07T17:00:00+08:00",
  "description": "Ate half a pouch of prescribed food",
  "quantity": "half a pouch"
}
```

Send an `Idempotency-Key` header when retrying a write. Repeating the same key and payload returns the existing record; reusing the key with different data returns HTTP 409. List records with `GET /api/v1/care-events`, optionally filtering by `pet_name` and setting `limit` (1–100).

Create a reminder with `POST /api/v1/reminders`, list active reminders with `GET /api/v1/reminders`, and cancel one with `POST /api/v1/reminders/{id}/cancel`. Recent delivery attempts can be read with `GET /api/v1/reminders/{id}/history`. Reminder creation requires a registered pet and an ISO-8601 due time with an explicit UTC offset. Set `recurrence` to `none` (default), `daily`, or `weekly`, and provide an IANA `timezone` such as `Asia/Shanghai` to preserve its local wall-clock time. Completing or cancelling a recurring reminder stops future occurrences. The API returns `due_state` as `upcoming`, `due`, or `cancelled`; times entered in the web UI use the device's local timezone. The API runs the persistent reminder loop in-process by default. To keep delivery independent of API restarts, set `PETCARE_REMINDER_WORKER_MODE=external` in `.env`, start the API, then start a second terminal with `./.venv/bin/python -m backend.app.workers.reminder_worker`. Both processes must use the same `.env` and database configuration (`DATABASE_URL` or the same SQLite path). To deliver while the browser is closed, install dependencies, generate VAPID keys, configure the three `PETCARE_VAPID_*` variables in `.env`, restart the API and worker, and enable **后台提醒** in the UI. In external mode, the worker must remain running and have outbound network access. Due reminders and retry state are stored in the configured database; abandoned claims are recovered after five minutes. If Web Push is not configured, the browser falls back to notifications while the page remains open.

```bash
./.venv/bin/pip install -r requirements.txt
./.venv/bin/python scripts/generate_vapid_keys.py
```

Copy the printed VAPID values into `.env`; set `PETCARE_VAPID_SUBJECT` to a valid `mailto:` contact. The private key is written to `data/vapid_private.pem` and ignored by Git. Keep it private.

This is a local API-key prototype, not production identity management. It has no user accounts, TLS configuration, rate limiting, or key rotation interface. Do not expose it to the internet or use real pet-owner records.

Run the same checks locally that GitHub Actions runs:

```bash
python -m ruff check .
python -m ruff format --check .
python -m unittest discover -s tests/integration -p 'test_*.py' -v
python scripts/evaluate_agent.py --mode offline
```

No paid model API is required for deterministic unit tests. Model-backed evaluation will be optional and will document provider, model version, and cost when enabled.

## Gemini model configuration

Create a Gemini API key in Google AI Studio and put it in the root `.env` file. Do not paste the key into source code or commit `.env`:

```bash
GEMINI_API_KEY=your-gemini-api-key
```

The MCP agent defaults to Google's OpenAI-compatible endpoint and model `gemini-3.6-flash`. To also use Gemini for care-event extraction in `POST /api/v1/chat`, set `MODEL_PROVIDER=gemini` in `.env` (the example file already does this).

Edit `MODEL_BASE_URL` and `MODEL_NAME` in `.env` if you want to override those defaults. Restart Uvicorn after changing `.env`.

`GEMINI_API_KEY` is used as a Bearer token by the Gemini OpenAI-compatible endpoint; `MODEL_API_KEY` can override it. `MODEL_BASE_URL` should be the API base URL without `/chat/completions`, which the clients append. For care-event capture, the model only proposes fields; Pydantic validation, clarification, user confirmation, and persistence stay in application code. For `/api/v1/agent/chat`, it selects only read-only MCP tools. To stop model calls from the extraction route, set `MODEL_PROVIDER=rule_based` and restart the server; the agent route still uses Gemini when `GEMINI_API_KEY` is set.

## Roadmap

### Phase 0 — Product and scenario specification

- Define supported workflows, ambiguous and duplicate inputs, multi-pet behavior, and safety boundaries in [`docs/product/`](docs/product/README.md).

### Phase 1 — Reliable care-event vertical slice (local prototype implemented)

- Parse natural-language input into a validated event draft, ask for missing required fields, and require confirmation before writes.
- Persist confirmed records in household-scoped SQLite or PostgreSQL with idempotency support and verify saved results before reporting success.
- Persist pending Agent care-event drafts and recover them by household for explicit approval or rejection after a page refresh or service restart.
- PostgreSQL models, versioned migrations, and a Compose runtime profile are implemented; production authentication and deployment hardening remain planned.

### Phase 2 — Reminders and operational reliability (implemented)

- One-time, daily, and weekly reminders support server-side Web Push, persisted status/attempt counts, bounded retries, manual retry, and visible failure explanations.
- Recurring reminders preserve the IANA timezone and local wall-clock time across daylight-saving transitions; completing or cancelling the series stops future occurrences.
- The PostgreSQL Compose deployment runs dedicated workers independently of API restarts and uses database claims to prevent duplicate concurrent sends. Worker heartbeat health checks, poll and delivery counters, bounded database-error backoff, Compose restart after repeated poll failures, and multiple-worker claim safety are implemented. High availability for the database and deployment remains planned.

### Phase 3 — Household knowledge retrieval (local prototype implemented)

- Import PDF, Markdown, or UTF-8 text, preserve source and section metadata, quarantine suspicious content, and search household-scoped passages.
- BM25 is the default; optional hybrid retrieval persists embeddings, runs sparse/dense search in parallel, fuses with RRF, and can rerank the candidate set.
- The agent can cite retrieved sources. Imported material is unverified reference information, not veterinary advice.

### Phase 4 — Evaluation, security, and interoperability (core local controls implemented)

- Run regression evaluations for extraction, clarification, tool use, retrieval, and safety.
- Keep expanding OpenTelemetry export, dashboards, and production alerting; local trace/span correlation, tool/model/RAG spans, token usage, and TTFT are implemented.
- Evaluate tool selection and answer grounding across multilingual pet-care scenarios.
- Compare a bounded workflow with more agentic or multi-agent alternatives using measured outcomes.

## Contributing

Issues and pull requests are welcome. For behavior changes, include the user scenario, expected state transition, tests, and evaluation impact. Do not include real pet-owner personal information, veterinary records, or API credentials in issues, fixtures, or logs.

## Disclaimer

PetCare Agent is an informational record-keeping and organization tool. It is not a veterinary medical device and does not replace professional veterinary advice, diagnosis, or treatment. In an emergency, contact a veterinarian or emergency clinic.

## License

License to be selected before public release.


## Module README index

The READMEs below explain each directory's intended responsibility, current scaffold status, and implementation constraints.

- [Backend](backend/README.md) · [Application](backend/app/README.md) · [Agent workflow](backend/app/agent/README.md) · [Agent nodes](backend/app/agent/nodes/README.md) · [Shared schemas](backend/app/schemas/README.md)
- [API](backend/app/api/README.md) · [API v1](backend/app/api/v1/README.md) · [Routes](backend/app/api/v1/routes/README.md) · [Core](backend/app/core/README.md)
- [Database](backend/app/db/README.md) · [Models](backend/app/db/models/README.md) · [Repositories](backend/app/db/repositories/README.md) · [Migrations](backend/migrations/README.md) · [Migration versions](backend/migrations/versions/README.md)
- [Retrieval](backend/app/retrieval/README.md) · [Services](backend/app/services/README.md) · [Tools](backend/app/tools/README.md) · [Workers](backend/app/workers/README.md) · [Observability](backend/app/observability/README.md)
- [Frontend](frontend/README.md) · [MCP adapter](mcp_server/README.md) · [Scripts](scripts/README.md)
- [Tests](tests/README.md) · [Unit tests](tests/unit/README.md) · [Integration tests](tests/integration/README.md) · [Security tests](tests/security/README.md)
- [Evaluations](evals/README.md) · [Datasets](evals/datasets/README.md) · [Reports](evals/reports/README.md)
- [Documentation](docs/README.md) · [Architecture](docs/architecture/README.md) · [Decision records](docs/architecture/decisions/README.md) · [Product](docs/product/README.md) · [Security](docs/security/README.md) · [Evaluation](docs/evaluation/README.md)
