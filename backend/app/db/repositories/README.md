# Repositories

This directory contains database access functions organized around domain aggregates. `HouseholdRepository` resolves API keys; `PetRepository` manages household-scoped profiles; `CareEventRepository` persists, filters, and summarizes household-scoped events; `ConversationRepository` stores household-scoped agent state; `ToolCallRepository` records sanitized tool execution status.

Every pet-data query must be scoped to an authorized household. Repositories should accept the authorization scope explicitly, use parameterized queries, and provide transaction-safe operations. Avoid returning unrestricted ORM objects across service boundaries.

`KnowledgeRepository` atomically upserts household-owned sources and chunks, and
loads chunks with an explicit household filter.
