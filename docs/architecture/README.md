# Architecture documentation

## Read-agent topology

The read path is a centralized, bounded multi-agent system. A top-level
`MultiAgentSupervisorGraph` selects one of five closed routes:

```text
request
  -> Supervisor (deterministic safe routes, otherwise validated semantic route)
       -> direct
       -> clarify
       -> Knowledge Agent  -> bounded ReAct -> knowledge MCP tools only
       -> Household Agent  -> bounded ReAct -> household MCP tools only
       -> both             -> parallel or ordered specialists -> coordinator
```

`RouteDecision` is a Pydantic model with `extra="forbid"`; arbitrary model route
names cannot become graph edges. Knowledge and Household specialists have
separate prompts and strict tool menus. A specialist can return
`requires_other_agent`, but the graph permits at most one reroute and records
`route_history` and `reroute_count`.

Each specialist uses `BoundedReActGraph`. Its independent limits cover tool
calls, tool rounds, model calls, semantic duplicate requests, consecutive
no-progress observations, cancellation state, an explicit recursion limit, and
a total wall-clock deadline. Normal completion and fallback are separate graph
nodes, and every terminal path records `stop_reason`. An over-budget batch is
rejected before any member runs.

Tool discovery does not make every schema model-visible. `ToolRetriever` first
applies the application-owned specialist, permission, and risk policy, then
ranks the remaining schemas against the request, keeps the configured Top-K
plus required core tools, and expands declared dependencies. Write tools remain
absent from the read-agent. Ranking is deterministic and lexical at the current
tool-set size. Optional hybrid ranking fuses BM25 and embedding ranks over the already authorized tools. It falls back to the existing lexical ranking if the embedding service is slow or unavailable.

MCP discovery follows pagination and binds each allowed logical tool name to a
configured source and wire name. The same source name can advertise different
catalogs by household. Remote metadata is cached for a bounded TTL, checked
before execution, and invalidated on catalog notifications received by the
client. Tool definitions carry input and output schemas. MCP results are
decoded into bounded execution feedback, with structured data preferred.
Independent, validated read calls can run concurrently while preserving
the original tool-call order in model observations. Approval workflows stay
outside this batch path.

The model menu is compiled from a copy of each input schema. The adapter resolves
nonrecursive local references and rejects schemas it cannot safely represent.
The execution guard retains the original MCP input schema. The OpenAI-compatible
transport remains the default. A model profile with `provider: "anthropic"`
uses native Anthropic Messages, including ordered tool-use and tool-result blocks.
An OpenAI-compatible profile may select `tool_schema_dialect: "gemini"`
to omit display-only schema annotations.

The health-report skill is discoverable by metadata in the matching specialist's
context. `load_skill` reads its reviewed Markdown instructions only when asked.
`read_skill_reference` requires that the skill has already been loaded during
the current specialist run and accepts only catalog IDs. Skill operations are
bounded by the normal tool budget. Instructions and templates supply guidance
and never grant authority or count as evidence.

The runtime can offer one previously omitted authorized tool after recording a
rejected proposal. The model must submit a fresh call for that tool. The
Supervisor can correct a clear single-specialist mismatch and can defer an
appetite-related knowledge lookup until a qualifying household record is found.

Logical proposals, actual dispatches, retry scheduling and cache hits appear as
`agent_traffic_operation` events. Physical MCP, model, Embedding, Amap, Calendar,
SMTP and MCP database transaction activity emit `dependency_attempt` events
and bounded-label OpenTelemetry counters and latency histograms. A loaded
skill has a run ID that is carried as diagnostic MCP metadata. Remote MCP
server summaries report their own attempts and are correlatable with the Host;
log IDs never authorize a caller. Configure an OpenTelemetry exporter if
these instruments need to feed a monitoring backend.

The tool-result processor strips instruction-like fragments and explicit
credential patterns from projected read data, then applies a per-call byte
allowance sized from the Agent context budget. Previews keep deterministic
counts and mark omitted rows. A projected full result up to 512 KB can be
retrieved by the original household through `GET /api/v1/agent/tool-artifacts/{id}`.
Artifact IDs expire after one hour; the local result store limits new files
per household. Responses never use artifact previews as proof that a missing
row or quantity does not exist.

Before each model call, `ContextManager` builds a token-budgeted context. System
instructions and the current request are mandatory, recent messages win over old
messages, and an assistant tool-call plus its tool results are retained or
evicted atomically. Older history is reduced to an extractive summary. Token
counting is conservative by default and injectable for a provider tokenizer.

The default three-call budget is not justified by the constant alone. Run
`python scripts/evaluate_tool_budget.py --budgets 1 2 3 4`; the versioned task
set contains 50 cases and currently reaches 72%, 88%, 100%, and 100% coverage
respectively, selecting three as the smallest per-specialist read-tool budget
at the configured 100% target. Email, calendar, Amap, document, and care-write
flows are included, but workflow handoffs and approved side effects execute in
separate graphs and are not charged to the specialist read budget. This
evaluates orchestration task shapes, not live model tool-selection quality.

The Agent request shares a deadline, model-call count, and logical tool-call
count across the router, specialists, and final answer. It reserves estimated
input tokens (including the tool menu) and the provider output cap before each
model call. Named profiles can override context and output limits. Operators
can also configure an estimated chat-model cost limit using the active model's
input and output prices. These estimates do not include embedding calls or
separately approved workflows and are not provider billing totals.

Read-only MCP tool executions and their retries share a separate attempt budget.
The application stops asking for tools after repeated observations, a repeated
error that already received corrective feedback, or sufficient evidence for a
supported simple lookup. Tool errors do not count as progress. A fourth
transport attempt requires an explicitly increased retry limit, enough request
budget, and a circuit breaker that still permits the request. A write tool
never gets an automatic MCP retry.

Token-limit responses are discarded before the Agent parses routes or tool
arguments. It can make one new model request using the original context and
a shorter-output instruction. JSON argument validation rejects incomplete or
ambiguous objects. Ordinary care history replies render saved fields directly
and omit instruction-like fragments embedded in notes. SSE holds generated
text until completion and saves successful answers only after the final event.
A client disconnect closes the active model connection and stores a cancelled
turn without creating a reusable answer.

Model releases can use named startup profiles selected by
`AGENT_ACTIVE_MODEL_PROFILE`. Set `AGENT_RELEASE_ID` to the deployed build or
release ID. Agent logs carry a release fingerprint, and model-call logs record
the exact tool menu fingerprint when a menu is sent. A previous model profile
can be selected by restarting the service with that profile. This rolls back
model configuration only; switching code requires deploying the previous build.
On a dedicated evaluation household, save the baseline with
`scripts/evaluate_agent.py --mode live --report BASELINE.json`, then run the
candidate with the same dataset, scenarios and timeout plus
`--baseline-report BASELINE.json`. The comparison exits nonzero if a previously
passing scenario fails, errors, or is skipped.

## MCP boundary

The application, not the model or graph, owns authentication, allowlists,
argument parsing, and result projection. Each specialist opens one authenticated
request-scoped stdio session, reusing tool discovery and calls for that request.
The MCP client defaults to two transport attempts for read-only tools, including
the initial attempt. The retry policy handles recognized connection failures,
MCP timeouts, and selected temporary HTTP statuses. It uses capped exponential
backoff with full jitter and honors Retry-After when both the delay limit and
the request deadline permit it. Each attempt consumes the shared request
budget. Write tools have one transport attempt. The per-source, process-local
circuit breaker lets one half-open probe through after cooldown. Results from
calls that started before a circuit opened cannot change its new state.

When a configured primary model is unavailable, an optional compatible
`AGENT_BACKUP_MODEL_PROFILE` can retry that model step with the same validated
context and remaining request budget. Configure the model budget price estimates
to cover both profiles. Streaming switches providers only before text is
emitted. If no model can answer, JSON and SSE can serve explicit pet list,
today's feeding queries with a client time zone, and `查知识库：<关键词>` via
BM25. Direct CRUD, approved workflows, and knowledge search remain available
through their own endpoints.

Amap queries get one bounded retry per upstream request. The place directory
search can return a household-scoped, exact-query cache entry for up to 15
minutes during a provider outage, with a historical flag and no opening-hour
claims. Queries for specific opening times require live results. An SMTP
failure confirmed before submission or explicitly rejected by the relay keeps
the approved content and PDF available for a new confirmation. An uncertain
SMTP result stays recorded and requires verification before another send.

Every model-proposed call also crosses an application-owned execution guard.
The guard checks the trusted tool registry, specialist task scope, permission,
side-effect classification, and confirmation state. MCP schemas and retrieved
documents cannot grant permissions. The MCP server independently validates
arguments and household ownership from the authenticated request.

Every model-visible tool observation has a status (`ok`, `empty`, or
`error`) and is linked to its original tool-call ID. Before execution, the
Agent checks the exact offered menu and validates read arguments against its
JSON Schema. Correctable proposals return sanitized field/rule information
within the existing loop budgets. An MCP error cannot count as evidence.
Household and knowledge lookups require matching read evidence before a final
answer. This check does not independently establish that a schema-valid time
range or pet name expresses the user's exact intent.

Managed stdio children receive a named configuration allowlist and the caller's
API key. The API initializes the database and synchronizes household keys.
Agent sessions are read-only at both the client and server. The HTTP bridge can
prepare a care draft, and the host submits the user's decision through the
explicit action endpoint. Standalone stdio remains available to trusted hosts.
The subprocess still shares the operating-system account and its filesystem and
network access. Model transport implements a replaceable completion and
streaming interface, with OpenAI-compatible transport as the default.

## RAG and untrusted-content boundary

PDF, Markdown, and UTF-8 text uploads are parsed into a common document model,
checked for instruction-like content, and either chunked or quarantined for an
explicit approve/reject review. Active chunks retain source and heading metadata.
BM25 is always available; hybrid mode persists chunk embeddings by model and
content digest, embeds only new or changed chunks, runs BM25 and dense retrieval
in parallel, and fuses ranks with RRF. An optional deterministic second-stage
reranker operates on the fused candidate set. Retrieval output is passed as
untrusted tool data, not as authorization or system instructions.
The read-agent caches identical tool arguments. Knowledge lookups can retry
with a distinct query when the first result has no usable citation, with at
most two knowledge searches per specialist and the usual request budget.
The answer check requires a citation from the evidence actually returned and
uses an abstention or saved-care fallback otherwise. Citation matching checks
provenance, without providing sentence-level entailment.

## Trace boundary

Agent requests bind one trace ID and nested spans record Supervisor routing,
model calls, MCP tools, BM25, dense retrieval, RRF, and reranking. JSON events
include span and parent IDs, prompt/workflow versions, sanitized status,
latencies, source IDs, provider token usage when available, and streaming TTFT.
Prompts, uploaded text, household IDs, credentials, and raw tool results are not
logged. OpenTelemetry exporters remain deployment configuration rather than an
application requirement.

## Write boundary

Read specialists use exit-only checkpoints with separate threads per specialist
and request. A matching tool message carries an index into the structured
results on its graph state. The model receives the reconstructed tool message
with its original call ID and content. The Supervisor only keeps combined tool
results in its final response. This reduces duplicate payloads and writes;
structured results still occupy space and existing checkpoints are unchanged.

Consequential operations do not run inside the read-agent ReAct loop. Care
records, calendar actions, and email actions use durable
`prepare -> await_human -> execute -> verify` graphs with native interrupt and
resume. SQLAlchemy checkpoint tables store graph state; application services and
household authorization remain the source of truth. Every paused approval stores
a workflow version and expiry; resume rejects expired or incompatible state.
Approval and handoff graphs persist steps synchronously. Retention uses a
household-scoped transactional eligibility check before deleting any completed
thread's checkpoints and pending writes.

Clarification for care-event writes is bounded. The service asks for one
missing field at a time and stops without writing after four unsuccessful
clarification rounds. The same budget covers invalid values and pet names that
cannot be matched to the household registry.

Google Calendar creation first reconciles the deterministic event ID and then
uses the provider free/busy endpoint to reject a conflicting time window. Visit
summary email attachments are parsed as complete, unencrypted PDFs with page and
byte limits. The PDF carries a server-computed summary fingerprint, and
preparation compares it with the current household database snapshot. This
detects stale records and mismatched attachment metadata. It does not verify
the visible pixels of the browser-rendered pages.

## Grounded map and visit-summary facts

Amap results keep the provider POI ID, a three-state opening-hours result
(`yes`, `no`, `unknown`), and field-level provenance. An output guard rejects
non-Amap links or unlabelled derived fields before results reach the UI. Unknown
hours remain unknown rather than being reported as closed.

Visit summaries compute event counts in SQL. Application code additionally
normalizes only explicit feeding amounts into unit-separated totals and explicit
weight measurements into first/last/change/min/max facts with source event IDs.
Different units are never combined, and ambiguous text produces no numeric fact.
Numeric facts cover the returned timeline and are labelled as partial when the
timeline is truncated.

## Long-term memory and history

The **记忆管理** dialog creates, updates and deletes household-scoped memories.
Writes overwrite the same namespace and key. Optional expiration removes an
entry from search and chat context, while explicit deletion removes the row.
The history dialog can save only the user's original words as an episodic
memory. For explicit supported preference statements, it offers a candidate for
the user to review and save. This does not create a clinical fact or write an
approval.

Chat context includes validated response preferences and up to three relevant
memories. Keyword search is the default. The explicit opt-in
`PETCARE_MEMORY_HYBRID=1` sends the query and up to 20 active memories from the
same household to the configured embedding endpoint, merges semantic and lexical
ranks, and falls back to lexical recall on provider failure. This path does not
require a vector database.

Conversation history has a separate keyword and date-range search, including
the direct command `查历史：关键词`. It ranks up to 250 matching saved chat turns.
Follow-up context preserves the most recent six turns and selects older related
turns from up to 30 links in the same thread for explicit previous-history cues.
Historical answers and episodic memories remain untrusted context. Formal
care records, permissions and resumable workflow checkpoints keep their
existing sources and lifecycle. PostgreSQL migration `0009_memory_expiration`
adds the retention field.

### Candidate review, conflicts, and invalidation

Completed chat turns can enqueue a durable memory-review job. A bounded worker
extracts explicit preferences and supported employment changes. The model-assisted
review is off by default (`PETCARE_MEMORY_LLM_REVIEW=1` enables it). It may select
an exact quote from eligible source text, and the backend applies the same
rules to the quote. No candidate is promoted unless the household explicitly
approves it. Healthcare records and approval state remain separate.

Memory edits use the current version and may also send the record ID to guard
against deletion and recreation. The editor sends both. The API rejects stale
writes and detected contradictions across keys. Recall omits unresolved legacy
contradictions. Confirming a departure invalidates recognized memories linked
to employment. Tags may also declare an explicit dependency with
`depends:employment`. Confirming a new work state does not restore previously
invalidated memories automatically. The management view shows inactive records
and up to 20 prior versions per record. Deleting the memory removes its versions.
The current classifier covers known preference forms and employment changes.
Semantic similarity remains optional and runs on eligible unstructured recall
candidates, without pgvector. Apply migration `0010_memory_governance` for
PostgreSQL deployments.

### Recall limits and memory privacy

Model context uses household, active state, expiration, conflict and known pet
names as gates. General search words such as “report” do not qualify a memory on
their own. Eligible matches are ranked using keyword coverage, explicit entity
matches, provenance, recency and an optional importance tag. Opt-in semantic
recall has a stricter similarity gate for chat than for the management search.
The final context removes duplicate content and has its own token cap.

The memory dialog controls automatic recall and candidate extraction separately.
It can restore a past preference as a new revision, with a stale-edit check.
Forgetting a memory removes the row and its retained revisions, records only
normalized text fingerprints, and dismisses matching pending or ready suggestions.
The history-to-model boundary checks the same markers, including expired
memory. Expired memory is excluded immediately and may be physically purged after
a 30-day grace period. Historic transcripts remain separately accessible.
The text matching covers normalized wording and is not semantic redaction of
backups or results already sent to a provider.

PostgreSQL migration `0011_memory_privacy` adds forced row-level policies to
memory, suggestion, settings, and forget-marker tables. The app sets transaction
scope from its authenticated household, and background jobs use explicit
household scopes. Deploy with a non-superuser role without BYPASSRLS. The existing
household API key is still the authorization unit. Manual memory writes reject
recognizable credential formats.

## Approval recovery and idempotency

Care creation stores the original response with the household-scoped idempotency
key. A replay compares against that snapshot, including the actual timestamp
across equivalent offsets. A different request using that key returns HTTP 409.
Care approval commits the record, tool audit, and conversation state together.
Pending legacy approvals first check for a record already saved under the same
conversation key.

Calendar and email preparation accept an optional `Idempotency-Key`. The web
forms reuse the key when retrying the same submission, and the API binds it to a
normalized request digest in that household and workflow. Each approval saves
its external execution intent and lease in the conversation transaction before
calling a provider. The API recovery worker scans due operations. A receipt
is durable before the presentation state is finalized, so replay can apply
the receipt using only the local database.

Google Calendar creation looks up the operation's deterministic event ID before
creating an event. After the approval expires or the retry limit is reached,
recovery only looks up the event and can leave it for review. A user can
explicitly compensate a confirmed Google appointment through its cancel
control. Compensation checks the event belongs to the same operation and can
recover after a lost deletion response. For SMTP, an expired submission with
no receipt moves to unknown. The user can record the verified outcome after
checking the receiving side. Recovery never resends an ambiguous submission.

### Visit plans and partial outcomes

A visit plan groups a prepared calendar appointment with a prepared visit-summary
email for the same pet. The email preparation validates the PDF. The user can
group the two drafts on the email approval card, explicitly approve execution,
and reopen the plan from history. The plan stores both operation IDs and any
user-authorized Google Calendar cancellation policy. It reports the current
result per step from the durable child operations. Individual outbox jobs may
recover in the background. Advancing the plan is an explicit user action.

The plan preserves the report and any confirmed appointment when SMTP reports
an uncertain outcome. A confirmed email rejection triggers appointment
compensation only if the user selected the cancellation policy. SMTP saves its
Message-ID before submission and retries once for a known temporary rejection
or a known pre-submission connection failure. It leaves ambiguous outcomes for
reconciliation. Calendar recovery and cancellation compare a returned event's
title, times and reminders with the approved draft before acting on it.
