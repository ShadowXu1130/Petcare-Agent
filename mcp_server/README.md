# MCP server

This directory provides a stdio server and an opt-in read-only Streamable HTTP server using the official Python MCP SDK. Its read tools are `list_pets`, `list_care_events`, `search_knowledge`, `summarize_care_events`, `get_knowledge_source`, and `search_vet_clinics`. The source lookup tool reads up to 20 passages for an exact source ID in the authenticated household and reports whether more passages exist. The chat agent uses the exact source when a follow-up refers to a single cited document.

`list_care_events` supports pet, event type, keywords, inclusive timezone-aware date filters, and pagination. Filtered calls return matching records and the total count. Unfiltered calls can request the same response with `include_total=true`. `summarize_care_events` returns complete counts by type and a bounded chronological timeline for a specified pet and time range.

Care-event writes follow an explicit confirmation workflow:

1. `prepare_care_event` validates the input, checks that the pet exists, and stores a pending draft. It does not create a care-event record.
2. The MCP host shows the returned `confirmation_summary` to the user and waits for explicit approval.
3. Only after approval, the host calls `confirm_care_event` with the draft's `conversation_id` and `user_confirmed=true`. This resumes the household-scoped `care-action:<conversation_id>` LangGraph interrupt and executes the chat service's idempotent confirmation path.
4. If the user declines, the host calls `cancel_care_event`; this rejects the same interrupt, marks the draft cancelled, and does not save an event.

The server cannot independently prove that a human approved a request: `user_confirmed` is a value supplied by the MCP client. A production host must gate the confirmation tool call on an actual user approval, and must not let the model set this flag by itself. The HTTP action endpoints remain the reference host implementation; the compatibility chat route and these MCP tools converge on the same durable approval graph.

## Install and run

From the project root, install dependencies and start the MCP Inspector:

```bash
source .venv/bin/activate
python -m pip install -r requirements.txt
export PETCARE_MCP_API_KEY='your-configured-household-key'
PYTHONPATH=. mcp dev mcp_server/server.py
```

The Inspector requires Node.js and `npx`. The server uses stdio, so it does not open an HTTP port. `PETCARE_MCP_API_KEY` selects the household whose records the MCP tools can read. If it is omitted, the server uses `PETCARE_API_KEY` or the configured `default` household key. For multiple households, set the MCP key explicitly. The server resolves the key to a household; tool arguments never accept a household ID.

### Optional Streamable HTTP

The HTTP entry point uses the same six read tools and requires the current household's
`X-API-Key` on every request. Each request resolves its own household identity. The
endpoint is stateless and exposes no care-event writes. The existing browser chat SSE
and HTTP MCP bridge are separate endpoints.

```bash
python -m uvicorn mcp_server.http_app:app --host 127.0.0.1 --port 8075 --env-file .env
```

To route Agent reads over that endpoint, set
`PETCARE_MCP_HTTP_URL=http://127.0.0.1:8075/mcp` in the API environment. Leave it unset
for stdio. For first-party remote deployments, use HTTPS and set
`PETCARE_MCP_ALLOWED_HOSTS` to the public endpoint hostname. An HTTP origin allowlist
can be configured independently. The configured endpoints must share this
application's trusted household authentication because the client forwards the
request's household API key.

`PETCARE_MCP_SERVERS_JSON` can route specific existing read permissions to different
trusted servers. The map key is the logical PetCare tool and the value is the tool
name on that server. Two servers can expose the same wire name without collisions.

```json
{"knowledge":{"url":"https://mcp.example.org/mcp","tools":{"search_knowledge":"search"}}}
```

Unmapped tools use the primary HTTP endpoint or stdio. The client follows catalog
pagination, keeps remote definitions per endpoint and household according to
`MCP_CATALOG_TTL_SECONDS`, and invalidates them on a tool-list change notification
when a server sends one. Failed or stale contracts cannot silently redirect a
tool to a different server. The built-in read-only server has a static tool set.

### Member identity and remote tool approvals

The direct MCP HTTP server can accept a Bearer JWT from a configured issuer.
Set `PETCARE_MCP_JWT_ISSUER`, `PETCARE_MCP_JWT_AUDIENCE`,
`PETCARE_MCP_JWT_PUBLIC_KEY_FILE` (an RSA public PEM) and
`PETCARE_MCP_MEMBERS_JSON`. Map the issuer's subject to a household and one
of `care_reader`, `knowledge_reader`, or `household_reader`. The server uses
this mapping for permissions and ignores role and household claims in the token.
Both the catalog and tool calls are scoped to the member role. Set
`PETCARE_MCP_REQUIRE_MEMBER_TOKEN=1` for a bearer-only deployment. The Agent's
API-key-based outbound client must use an upstream that accepts its household keys.

Set `PETCARE_MCP_TOOL_APPROVALS_JSON` to require remote tool-contract review.
Map source name (`primary` for the default HTTP source) to logical tool names.
Each entry specifies an approval status and, when approved, a version and a
contract digest. Compute the digest from the reviewed SDK Tool definition using
`fingerprint(declared_contract(tool))`; the contract covers the description,
input schema, and output schema. Remove or revoke an entry to deny that tool.
A changed remote contract is unavailable until its digest is reviewed and
configured. API and Agent read outputs apply application-owned field projections
before returning structured results.

### Optional PostgreSQL row policies for MCP reads

After migrations, review and apply [mcp_read_rls.sql](../backend/db_ops/mcp_read_rls.sql)
as the database administrator. Enable this only after granting the service login
permission to switch to the dedicated `petcare_mcp_reader` role. Use an existing
table-owning service role for the application's ordinary operations or provision
the existing non-owner roles with their own table policies before enabling RLS.

Set `PETCARE_MCP_POSTGRES_RLS=1`. Each MCP read connection switches to the
restricted role and sets the authenticated household for that transaction.
Application SQL filters still apply. Authentication and the audit ledger use the
ordinary connection scope. Under this role, hybrid retrieval can read existing
cached embeddings and keeps newly generated vectors in memory.

### Admission control and contract releases

The HTTP transport bounds request bodies and enforces request rate and
in-flight limits per household within each process. Configure
`PETCARE_MCP_REQUESTS_PER_MINUTE`, `PETCARE_MCP_BURST` and
`PETCARE_MCP_MAX_INFLIGHT` if the defaults do not fit the deployment.
Deployments with multiple workers should also enforce a shared limit at the gateway.

Run `python scripts/check_mcp_contracts.py` to compare the live tool definitions
with the reviewed snapshot. The checker evaluates input and output schemas in
opposite compatibility directions and flags uncertain changes for review.
For a breaking contract, keep the old wire name or endpoint available to old
clients and approve a new mapping and digest before switching clients. Capture
a new baseline with `--write-baseline` only after reviewing the change. CI
covers pinned and current compatible Python SDKs, stdio and Streamable HTTP,
legacy raw JSON-RPC and a Node HTTP client.

### Mainland China clinic lookup

Set `PETCARE_AMAP_KEY` in the server environment to an Amap Web Service API
key. Call `search_vet_clinics` with a city or district, optionally a landmark,
a desired day, and whether a phone number is required. A landmark lookup
searches within 5 km after resolving it. Results retain raw Amap hours and
source links. Reported weekend hours are ranked first, with unconfirmed
schedules clearly labeled. The tool does not book appointments.
