# API layer

This package exposes the application over HTTP. The current API includes a public health endpoint and API-key-protected pet, care-event, visit-summary, reminder, knowledge, chat, and MCP-agent routes. The API key resolves to a household scope used by application services and repositories. The MCP routes launch the local stdio server as a subprocess, discover its tools with the Python MCP client, and call only an allowlisted tool set. User accounts and production authentication are not implemented.

Keep endpoint handlers focused on transport concerns: parse and validate requests, obtain the authenticated principal, call a service, and map results to stable response schemas. Do not put model-driven authorization or business rules in routes.

`GET /api/v1/mcp/tools` lists the HTTP bridge's permitted MCP tools. `POST /api/v1/mcp/tools/call` accepts read tools and `prepare_care_event`. Both require `X-API-Key`; the child MCP process operates within the same household. Use the returned conversation ID with `/api/v1/agent/actions/{conversation_id}/approve` or `/reject` after an explicit user decision.

`POST /api/v1/agent/chat` defaults to Gemini 3.6 Flash via Google's OpenAI-compatible Chat Completions endpoint. Set `GEMINI_API_KEY` (or override it with `MODEL_API_KEY`) before starting the server. `MODEL_BASE_URL` and `MODEL_NAME` can override the Gemini endpoint and model. The agent selects only read-only MCP tools and never receives write tools.
