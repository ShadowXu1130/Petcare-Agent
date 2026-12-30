# Agent workflow

This package implements the first bounded pet-care assistant workflow. Extraction defaults to deterministic rules; Gemini 3.6 Flash can be enabled with `MODEL_PROVIDER=gemini` and `GEMINI_API_KEY`. The generic OpenAI-compatible adapter is also available for other providers.

## Planned flow

1. Classify the request and extract only user-grounded details.
2. Validate pet identity and required event fields.
3. Ask for clarification or confirmation when policy requires it.
4. Call the application service after the user confirms the draft.
5. Verify the result and compose a response from that result.

The compatibility `/api/v1/chat` flow stores business conversation state, requests missing fields, and presents a draft for confirmation. Once a draft is actionable, it arms the same durable `care-action:<conversation_id>` LangGraph interrupt used by `/api/v1/agent/actions`; confirmation, duplicate override, and cancellation resume that graph instead of writing through a separate route-specific branch. `draft_only=true` can advance clarification but cannot resolve the interrupt or write. The optional model proposes fields; code validates them and the user confirms before the allowlisted write tool runs. Tool outcomes are audited without storing raw input values. The default rule-based parser recognizes only a limited set of phrases.

`POST /api/v1/agent/chat` and `POST /api/v1/agent/chat/stream` share a top-level `MultiAgentSupervisorGraph`. Its validated route is one of `knowledge`, `household`, `both`, `direct`, or `clarify`. Knowledge and Household specialists have independent prompts and disjoint read-tool policies; `both` runs them in parallel or dependency order and then coordinates verified results. One bounded specialist reroute is supported. Each specialist runs `model -> tools -> model` in a bounded ReAct subgraph with separate normal and fallback terminal nodes. Limits cover tool calls, tool rounds, model calls, repeated semantic requests, no-progress observations, total deadline, and graph recursion. The API records a structured `stop_reason` and never truncates an over-budget batch into a partially executed batch. The default three-call budget is selected by `scripts/evaluate_tool_budget.py`, not inferred from the constant alone. The workflow discovers MCP schemas at runtime and reuses one authenticated stdio session for all calls in that specialist request. Veterinary visit summaries require an explicit pet, date range, and timezone; the model must ask for clarification when any are missing. Write tools are excluded from every specialist's tool list; care-event writes continue through the explicit confirmation flow.

Runtime discovery is followed by request-aware retrieval: application code filters schemas by specialist, permission, and risk before ranking, keeps a configurable Top-K plus core tools, and expands declared dependencies. The model therefore never receives the complete discovered registry. Model messages are built under an explicit input budget: system instructions and the current request are mandatory, recent history wins over older history, and a tool-call/result group is never split by truncation.

Durable user memory is opt-in through `/api/v1/memories`. It is household-scoped, searchable, editable by key, and deletable. Ordinary chat does not automatically promote model output into long-term memory. Retrieved memory is labeled as untrusted context and cannot authorize a tool or approve a side effect.

Each read specialist gets a household-scoped checkpoint thread keyed by its specialist and request ID. Read-only graphs checkpoint on exit. Structured tool results are stored once per read state, with references in matching tool messages expanded at the model boundary. Approval and handoff graphs use synchronous checkpoints for resumable decisions. Checkpoints, parent links, and pending writes use `agent_graph_checkpoints` and `agent_graph_writes`; `agent_graph_threads` records lifecycle state and timestamps. Retention rechecks that a thread is completed and past the cutoff inside the deletion transaction before removing its state.

Run `python scripts/prune_agent_checkpoints.py` for a read-only preview. Add `--apply` only after reviewing the household and thread IDs. The default cutoff is 30 days and can be set with `PETCARE_AGENT_CHECKPOINT_RETENTION_DAYS` or `--retention-days`; `--limit` bounds each run. Active and paused threads are excluded even when older than the cutoff.

Application workflow handoffs use a second `handoff:<request_id>` graph thread and a native LangGraph interrupt. The SSE `workflow` event carries the public request ID and interrupt metadata. After the client successfully opens the requested form, it calls `POST /api/v1/agent/chat/{request_id}/handoff/resume` with `opened`; abandoning the handoff uses `cancelled`. This decision only resolves orchestration. It never approves a calendar event, care record, email, or other side effect, which continue through their existing explicit confirmation endpoints.

Care-event proposals use a durable `care-action:<conversation_id>` LangGraph thread under `/api/v1/agent/actions`, the compatibility `/api/v1/chat` route, and the MCP draft-confirm-cancel tools. Its explicit path is `prepare -> await_human -> execute -> verify`: preparation stores the `agent_conversations` business record and pauses at a native interrupt without writing an event; approval or rejection resumes the same household-scoped checkpoint. Approval still requires a separate explicit decision and all writes pass through the existing idempotent `ChatService`; rejection never writes. If a duplicate appears between preparation and execution, verification loops back to a second interrupt so overriding it requires another explicit approval. Same-decision retries are idempotent, conflicting decisions fail, and pending rows created before this graph migration are attached to a new interrupt on first resolution. `GET /actions/pending` and the UI continue restoring the business drafts after page or process restarts.

Calendar and visit-summary email approvals use `external-action:<kind>:<operation_id>` threads with the same prepare, interrupt, execute, and verify boundary. Their existing resolvers retain authority over provider-specific behavior. A claimed Google Calendar approval can resume after a provider failure and reconcile the deterministic event ID; it cannot be changed into a rejection after submission starts. Email submission keeps its accepted, submitting, and unknown outcomes, and a completed or uncertain attempt is never sent again by a graph retry. PDF bytes remain only in the protected business draft and are removed from public responses, interrupt payloads, and graph checkpoints. Pre-migration pending calendar and email rows are armed with an interrupt when first resolved.

Google Calendar checks the target calendar's free/busy window before creating a new event. Summary-email PDFs must be structurally valid, unencrypted, within byte/page limits, and carry a SHA-256 manifest for the selected pet, date range, and ordered event IDs. Preparation re-reads those household records and rejects stale or mismatched attachments before an approval can be created.

All newly paused care, calendar, and email approvals carry a workflow version and an expiry timestamp. Resume validates both values and rejects stale state; after expiry or a breaking workflow upgrade, the user must review a freshly prepared proposal.

Keep model output separate from authorization decisions. Record workflow and prompt versions so behavior can be evaluated and audited. Prefer deterministic application logic for validation and routing.

### Simulated calendar appointments

In chat, ask to add a pet's follow-up appointment to the calendar. Choose or
verify the registered pet, exact date, UTC offset, duration and reminder in
the form, then select **预览预约**. The approval card shows the destination
as **PetCare 模拟日历**. Pending cards return after a page refresh.

Approving creates a simulated event with the operation ID as its event ID.
A repeated approval returns the same event. Rejection closes the draft.
The decision and recovery position are stored in the household-scoped external-action graph.
In conversation history, open the completed appointment to download its
`.ics` file. The file carries the appointment time and optional alarm for
import into a calendar app. The simulated calendar does not send a background
notification or sync to an external calendar account.

### Direct creation in Google Calendar

For a local demo, create a separate calendar named **PetCare Demo** and copy
its Calendar ID from Google Calendar settings. Enable the Google Calendar API
in a Google Cloud project, then create a Web application OAuth client. For
one-time credential setup with [OAuth Playground](https://developers.google.com/oauthplayground/),
register `https://developers.google.com/oauthplayground` as a redirect URI and
enable **Use your own OAuth credentials** in Playground settings. Authorize as
the owner of the demo calendar with the
`https://www.googleapis.com/auth/calendar.events.owned` and
`https://www.googleapis.com/auth/calendar.events.freebusy` scopes, then exchange
the code for a refresh token. If your OAuth app is in Testing mode, add the
authorizing Google account as a test user.

Set the `PETCARE_GOOGLE_CALENDAR_*` values from `.env.example` in the backend
service's environment and recreate that service. These settings connect one
PetCare household to one Google calendar. Keep the client secret and refresh
token server-side. Compose services sharing the same `.env` can inherit the
same settings, so use a service-specific environment override if you only want
the Demo service to have Google access.

The approval card shows the configured calendar name. Approval writes the
event directly, using the operation ID as the basis of the Google event ID.
If the provider response is lost, retry the same approval so the app can recover
the event by ID. The history entry links to the event in Google Calendar. Without
a configured Google calendar, the simulated calendar and its download remain available.

### Emailing a visit summary

Generate a visit summary and choose **发给兽医**, or ask in chat to send the
summary you just generated. Enter the recipient, review the subject and body,
and preview the attached PDF before approving. Drafts and send results remain
in household history. The attachment limit is 8 MiB.

Set the `PETCARE_SMTP_*` variables from `.env.example` in the backend service
environment. The service uses authenticated SMTP over implicit TLS. Bind the
configuration to the intended household and keep credentials server-side.

Approval claims a single send attempt before calling SMTP. A relay acceptance
is recorded with the message ID, but does not guarantee inbox delivery. A
timeout or interrupted attempt is never sent again automatically. Check the
recipient or relay logs before creating a replacement draft.
The approval graph can retry configuration or pre-submission failures, but once
submission is claimed it preserves the resolver's accepted or unknown terminal result.
