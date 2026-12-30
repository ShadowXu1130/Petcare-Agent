# Migration versions

Store ordered Alembic revision files here. Revision `0001_core_pet_tables`
creates the initial household, pet, and care-event schema; revision
`0002_supporting_tables` adds the other current SQLite domains.
Revision `0003_widen_tool_conversation_id` allows the `mcp:` prefix used by
conversation IDs in the tool-call audit log.
Revision `0004_agent_graph_checkpoints` adds household-scoped LangGraph
checkpoint and pending-write tables for durable agent execution.
Revision `0005_graph_thread_lifecycle` records active, paused, and
completed threads so retention cleanup can delete only explicitly completed work.
Revision `0006_agent_memories` adds explicit household-scoped long-term memory
with a unique namespace/key identity and search indexes.
Revision `0007_retrieval_hardening` adds quarantine/security metadata to knowledge
documents and model/digest/vector fields for persistent chunk embeddings.

Each revision should have a concise purpose, deterministic upgrade steps, and a tested downgrade when supported. Keep data migrations bounded and safe to retry where possible.
Revision identifiers must remain within Alembic's 32-character `version_num`
column; the unit migration contract enforces that limit.

- `0008_operation_recovery` adds immutable care-event creation snapshots and a
  due-time index for the external-action outbox. Existing in-flight calendar
  and SMTP operations are scheduled for recovery. Existing keyed care records
  are readable without a snapshot. On the first edit after upgrade, their
  then-current contents are frozen before the edit is applied.
