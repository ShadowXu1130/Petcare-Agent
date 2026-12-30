# Security documentation

# Security notes

## Current prototype controls

- Pet, care-event, conversation, and tool-call data are scoped to the household resolved from `X-API-Key`.
- API keys are hashed with SHA-256 before they are stored in SQLite. Configure keys with `PETCARE_API_KEY` or `PETCARE_HOUSEHOLDS_JSON`; do not commit real keys.
- The model does not select its own authorization scope. The API derives the household from the key and passes that scope through services and repositories.
- Care-event writes use an allowlisted tool, schema validation, and explicit user confirmation in the chat flow.
- Audit records store submitted field names and sanitized outcomes rather than the full tool arguments.

## Limits and next controls

This is a local prototype. It has no user accounts, TLS configuration, rate limiting, key rotation interface, or automated security regression suite. Do not expose it to the internet or use real pet-owner records. Add tests for missing/invalid keys, cross-household reads and writes, conversation-id reuse, and idempotency behavior before treating these controls as verified.

Imported knowledge documents and retrieved passages must be treated as untrusted input. Prompt instructions are not an authorization boundary; enforce permissions in application code and test attempts to bypass them. Owner-provided material is reference data, not verified clinical guidance.
