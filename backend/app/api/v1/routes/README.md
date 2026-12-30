# API routes

This directory contains thin FastAPI route modules. `pets.py` manages household pet profiles; `care_events.py` provides structured event writes, history filters, edits, and factual visit summaries; `chat.py` exposes the clarification and confirmation workflow; `knowledge.py` imports, searches, and manages household-scoped knowledge sources; and `reminders.py` manages one-time and recurring reminders, browser push subscriptions, and household-scoped delivery history. `agent.py` provides a separate read-only MCP-backed answer flow. There is no separate document-upload route; Markdown and plain-text imports use the knowledge API.

Routes delegate to services and require the API-key household dependency for pet data. They return explicit status codes and avoid exposing internal model prompts or sensitive records in errors. `/health` remains public.
