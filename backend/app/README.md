# Application package

This package contains the FastAPI application and domain workflows. The app currently registers health, care-event, pet-profile, and rule-based chat endpoints. The chat flow can collect missing details and request confirmation before saving; it can also answer recent-history questions through a read-only, household-scoped tool.

## Planned responsibilities

- Assemble the application and versioned API router.
- Load validated configuration and initialize shared dependencies.
- Keep HTTP handlers thin; put use-case logic in services.
- Route agent actions through permission-checked tools and verify persisted outcomes.

Add implementation notes here when module boundaries or startup behavior are established.
