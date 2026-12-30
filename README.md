<h1 align="center">PetCare Agent</h1>

<p align="center"><strong>A local-first assistant for daily pet care and veterinary visits</strong></p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&amp;logoColor=white" alt="Python 3.12">
  <img src="https://img.shields.io/badge/FastAPI-ASGI-009688?logo=fastapi&amp;logoColor=white" alt="FastAPI ASGI">
  <img src="https://img.shields.io/badge/LangGraph-1.x-466F64" alt="LangGraph 1.x">
  <img src="https://img.shields.io/badge/MCP_SDK-2.3_to_%3C3-7950A1" alt="MCP SDK 2.3 to below 3">
  <img src="https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&amp;logoColor=white" alt="PostgreSQL 16">
  <a href="https://github.com/ShadowXu1130/Petcare-Agent/actions/workflows/ci.yml"><img src="https://github.com/ShadowXu1130/Petcare-Agent/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
</p>

<p align="center"><strong>English</strong> · <a href="README.zh-CN.md">简体中文</a></p>

<p align="center"><a href="#what-you-can-do">Features</a> · <a href="#quick-start">Quick start</a> · <a href="#architecture">Architecture</a> · <a href="#api-surface">API</a> · <a href="#verification-and-benchmarks">Evaluation</a></p>

PetCare Agent is a local-first assistant for pet households. It turns natural-language updates into structured care records, answers questions from saved records and imported documents, and prepares a factual timeline for veterinary visits. A user can export the timeline as a PDF, approve an email to their veterinarian, or schedule a follow-up appointment.

The project uses **FastAPI**, **LangGraph**, **MCP**, and **PostgreSQL/SQLite**. Its browser UI is served by FastAPI and can run without a separate frontend build. The isolated demo uses fictional pets and can be explored without a model key by browsing the management panels.

## What you can do

| Workflow | What the system delivers |
| --- | --- |
| **Record daily care** | Register pets, draft feeding, medication, symptom, weight, or appointment records, clarify missing fields, and save after confirmation. Browse and filter saved records or export them as CSV. |
| **Ask about a pet** | Query household records, imported knowledge, or both in one turn. The Agent attaches source references to supported knowledge claims and can ask for clarification when the pet, timeframe, or intent is ambiguous. |
| **Prepare a veterinary visit** | Select a pet and time range, review a timeline with record counts, and export a PDF. Optionally look up nearby clinics using Amap or approve delivery through SMTP and Google Calendar. |
| **Schedule reminders** | Create once, daily, or weekly reminders. Recurring reminders preserve local time in the configured IANA time zone. With VAPID and a running worker, Web Push supports background delivery. |
| **Manage documents and memory** | Import PDF, Markdown, or text; review quarantined documents; manage explicit preferences and their version history. Users can update, restore, expire, or delete memory independently of care records. |

PetCare Agent is a record-keeping and coordination tool. It does not diagnose, prescribe, or change veterinary instructions.

## Quick start

### Run locally with SQLite

Requires Python 3.12. From a fresh checkout:

```bash
git clone https://github.com/ShadowXu1130/Petcare-Agent.git
cd Petcare-Agent
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
test -f .env || cp .env.example .env
python -m uvicorn backend.app.main:app --reload --host 127.0.0.1 --port 8000
```

Open the [web app](http://127.0.0.1:8000/app/) or [interactive API docs](http://127.0.0.1:8000/docs). Enter `PETCARE_API_KEY` from `.env` in the web app or through **Authorize** in Swagger. The example value is intended for local development. Register a pet before creating a care record. Set `GEMINI_API_KEY` in `.env` and restart for model-powered chat. The application's default SQLite database is `data/petcare.db` when no database override is configured.

### Run an isolated demo

After creating the virtual environment and `.env` as above, seed the fictional household and start its Docker Compose service:

```bash
python scripts/seed_demo_data.py
docker compose --profile demo up --build -d pet-care-demo
```

Open [the demo on port 8001](http://127.0.0.1:8001/app/). Try browsing Mochi's care history or preparing a visit summary. With a model key configured, ask “结合 Mochi 的护理记录和知识库里的就诊记录，分别说明两边查到了什么？” Demo records persist separately in `data/demo/petcare.db`. See the [demo setup and reset instructions](scripts/README.md#isolated-demo-data).

### Run with PostgreSQL and a reminder worker

Set `PETCARE_API_KEY` and `POSTGRES_PASSWORD` in `.env`, then run:

```bash
docker compose up --build -d
```

Compose initializes PostgreSQL with Alembic before starting the API and a separate reminder worker. The web app is on port 8000, and PostgreSQL data persists in the `postgres_data` volume. The API binds to loopback. See [database migrations and rollback](backend/migrations/README.md) and [backup and recovery commands](scripts/README.md).

| Configuration | When to set it |
| --- | --- |
| `PETCARE_API_KEY` | The household credential used as `X-API-Key`. Keep the real value in `.env`. |
| `GEMINI_API_KEY`, `MODEL_BASE_URL`, `MODEL_NAME` | Configure the model-backed Agent. The default connection uses Google's OpenAI-compatible endpoint; model profiles can select another supported adapter. |
| `KNOWLEDGE_RETRIEVER`, `KNOWLEDGE_VECTOR_BACKEND`, `KNOWLEDGE_RERANKER` | Choose retrieval and reranking. BM25 is the default and fallback. Optional vector retrieval uses the in-memory backend by default and requires an embedding model. |
| `PETCARE_GOOGLE_CALENDAR_*`, `PETCARE_SMTP_*`, `PETCARE_AMAP_KEY` | Enable calendar, email, and clinic search as needed. |
| `PETCARE_VAPID_*`, `PETCARE_REMINDER_WORKER_MODE` | Configure background push and choose embedded, external, or disabled worker mode. |

See [the environment template](.env.example) for supported settings. Keep credentials, database files, backups, and personal documents out of version control.

## Architecture

```mermaid
flowchart TD
    UI["Browser UI or API client"] --> API["FastAPI · household authorization"]
    API --> Supervisor["LangGraph Supervisor"]
    Supervisor --> Household["Household specialist · bounded ReAct"]
    Supervisor --> Knowledge["Knowledge specialist · bounded ReAct"]
    Household --> MCP["MCP discovery, tool policy, and validation"]
    Knowledge --> MCP
    MCP --> Records["Pet and care records"]
    MCP --> Retrieval["BM25 and embeddings · RRF · optional reranking"]
    API --> Approval["Draft → approval → execute → verify"]
    Approval --> Outbox["Persistent checkpoint and Outbox"]
    Outbox --> Providers["Calendar and SMTP"]
    Records --> DB["PostgreSQL or SQLite"]
    Outbox --> DB
```

- **Orchestration.** The Supervisor chooses household, knowledge, both, direct reply, or clarification via a structured routing contract. Dual-specialist tasks can run in parallel or in dependency order. Each specialist sees a task-filtered MCP tool menu and runs with call, round, and time budgets, duplicate and no-progress detection, and explicit termination reasons.
- **Evidence.** Household records and imported documents are retrieved through separate scopes. The document pipeline parses, cleans, and chunks sources before indexing. Hybrid search combines lexical and dense ranks with RRF. Evidence checks constrain delivery to what the retrieved material supports, with citations and abstention when evidence is insufficient.
- **Approval and recovery.** Care writes and external delivery use persisted drafts and explicit approval. Calendar and email workflows bind delivery to the approved input, record provider outcomes, and use leases and idempotency controls during retries. A visit-plan worker can resume after the calendar step; approval expiry, revoked authority, or changed source records can block further work.
- **Context and privacy.** The Agent bounds conversation history, tool observations, memory, and output separately. It can retain structured task decisions and references during compaction. Memory is scoped to a household and cannot grant tool permissions. Database records remain authoritative for care history.

See [architecture and decisions](docs/architecture/README.md), [MCP interoperability](mcp_server/README.md), and [security boundaries](docs/security/README.md) for details. The API-key identity scheme is intended for local or trusted deployments. An internet-facing deployment requires its own authentication, transport security, and operational configuration.

## API surface

Protected routes under `/api/v1` accept the household's `X-API-Key`. The [OpenAPI UI](http://127.0.0.1:8000/docs) documents request schemas.

| Endpoint | Purpose |
| --- | --- |
| `GET /health` | Public health check |
| `GET /api/v1/pets`, `GET /api/v1/care-events` | Browse profiles and filter care history |
| `POST /api/v1/agent/chat`, `POST /api/v1/agent/chat/stream` | JSON and SSE Agent answers |
| `POST /api/v1/agent/actions`, `POST /api/v1/agent/actions/{conversation_id}/approve` | Prepare a durable care draft and approve it |
| `GET /api/v1/care-events/visit-summary`, `POST /api/v1/agent/actions/visit-plans` | Assemble a factual timeline and prepare coordinated delivery |
| `POST /api/v1/agent/read-tasks`, `POST /api/v1/agent/read-tasks/{task_id}/advance` | Start or resume a persisted read-only task |
| `POST /api/v1/knowledge/documents`, `GET /api/v1/knowledge/search` | Manage knowledge and retrieve passages |
| `GET /api/v1/memories`, `POST /api/v1/memories` | Retrieve or save explicit household memory |
| `GET /api/v1/mcp/tools`, `POST /api/v1/mcp/tools/call` | Discover and invoke permitted tools through the HTTP bridge |

For example, with the seeded demo and a model configured:

```bash
curl --no-buffer http://127.0.0.1:8001/api/v1/agent/chat/stream \
  -H "X-API-Key: ${PETCARE_API_KEY:-local-dev-key-change-me}" \
  -H "Content-Type: application/json" \
  -d '{"message":"Mochi 最近一次喂食记录是什么？"}'
```

Set the shell variable `PETCARE_API_KEY` to the same value as the demo's `.env` if you changed the default.

## Verification and benchmarks

GitHub Actions runs lint, formatting, Python and frontend intent tests, offline engineering gates, PostgreSQL checks, and MCP compatibility tests against a pinned minimum SDK and the current supported range. The following measurements characterize the recorded test workloads.

| Evaluation | Recorded result | Scope |
| --- | --- | --- |
| Local workflow matrix | **300/300** across six categories; **60/60** on the fixed acceptance subset | API and MCP contracts, evidence replay, approvals, memory, and controlled recovery faults |
| RAG retrieval | **200 questions / 50 synthetic documents**. On 140 answerable questions, Recall@3 was **100% BM25**, **76.4% dense**, **99.3% RRF**, and **100% RRF + lexical reranking** | Local retrieval on a synthetic corpus; 60 unanswerable questions were evaluated separately through evidence replay |
| API concurrency | **1,800 requests** with zero errors across concurrency **1, 5, 10**. P95 was **19.84, 128.11, 238.34 ms**, respectively | In-process ASGI on a local Mac, isolated SQLite, scripted model and MCP fixtures |
| Failure recovery | Worker resumed an approved plan after a process exited following calendar creation. Calendar creation and email delivery each occurred once. Revoking the approving key before recovery resulted in zero email sends. | Real local process exit and persisted state with simulated external providers |

The full live-model repeat study and expanded architecture, ReAct, context, and RAG generation runs were interrupted by Gemini HTTP 429. Their results remain separate from the local benchmark figures.

```bash
python -m ruff check .
python -m ruff format --check .
python -m pytest -q tests/unit tests/integration
node --test tests/frontend/*.test.cjs
python scripts/check_mcp_contracts.py
python scripts/evaluate_engineering.py
python scripts/evaluate_local_workflow_matrix.py --split holdout
```

See the [evaluation guide](evals/README.md), [dataset and holdout definitions](evals/datasets/README.md), and [benchmark reproduction notes](docs/agent-api-performance.md).

## Repository layout

```text
backend/      FastAPI routes, Agent workflows, domain services, workers, migrations
frontend/     Browser UI, SSE client, and visit-summary PDF export
mcp_server/   Stdio and Streamable HTTP servers, tool contract baseline
knowledge/    Example source material
evals/        Versioned synthetic scenarios and acceptance definitions
scripts/      Demo seeding, evaluation, benchmarking, and maintenance tools
tests/        Unit, integration, PostgreSQL, MCP, and frontend checks
docs/         Architecture, security, evaluation, and operational documentation
```

For contributions, include a reproducible scenario and the expected state change or result. Use fictional fixtures in issues and pull requests. See the [documentation index](docs/README.md) for module guides.

No license is currently specified in this repository.
