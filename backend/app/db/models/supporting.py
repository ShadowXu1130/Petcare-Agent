"""Remaining PostgreSQL tables from the current SQLite schema."""

from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db.models.base import Base
from backend.app.db.models.types import UTCDateTime


class HouseholdAPIKey(Base):
    __tablename__ = "household_api_keys"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    household_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("households.id"), nullable=False
    )
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class AgentStreamEvent(Base):
    __tablename__ = "agent_stream_events"
    __table_args__ = (Index("idx_agent_stream_expires", "expires_at"),)

    household_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("households.id"), primary_key=True
    )
    run_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(24), nullable=False)
    data_json: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


class AgentReadTask(Base):
    __tablename__ = "agent_read_tasks"
    __table_args__ = (
        Index("idx_agent_read_task_expiry", "expires_at"),
        Index("idx_agent_read_task_lease", "lease_until"),
    )

    household_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("households.id"), primary_key=True
    )
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    specialist: Mapped[str] = mapped_column(String(16), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    result_json: Mapped[str | None] = mapped_column(Text)
    stop_reason: Mapped[str | None] = mapped_column(String(40))
    lease_id: Mapped[str | None] = mapped_column(String(32))
    approving_key_id: Mapped[str | None] = mapped_column(String(36))
    lease_until: Mapped[datetime | None] = mapped_column(UTCDateTime())
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False)


class Reminder(Base):
    __tablename__ = "reminders"
    __table_args__ = (
        CheckConstraint("recurrence IN ('none', 'daily', 'weekly')", name="recurrence"),
        CheckConstraint(
            "status IN ('scheduled', 'cancelled', 'completed')", name="status"
        ),
        CheckConstraint(
            "delivery_status IN ('pending', 'sending', 'delivered', 'failed')",
            name="delivery_status",
        ),
        Index("idx_reminders_household_due", "household_id", "status", "due_at"),
        Index(
            "idx_reminders_delivery_due",
            "status",
            "delivery_status",
            "due_at",
            "next_attempt_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    household_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("households.id"), nullable=False
    )
    pet_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("pets.id"), nullable=False
    )
    pet_name: Mapped[str] = mapped_column(String(255), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    due_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    recurrence: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="none"
    )
    timezone: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default="UTC"
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    cancelled_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    delivery_status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="pending"
    )
    delivery_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    next_attempt_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    delivery_claimed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    delivered_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    last_delivered_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    last_delivery_error: Mapped[str | None] = mapped_column(Text)


class ReminderDeliveryHistory(Base):
    __tablename__ = "reminder_delivery_history"
    __table_args__ = (
        CheckConstraint("channel IN ('web_push', 'browser')", name="channel"),
        CheckConstraint("outcome IN ('success', 'failure')", name="outcome"),
        CheckConstraint("attempt >= 0", name="attempt_nonnegative"),
        UniqueConstraint(
            "reminder_id",
            "occurrence_due_at",
            "channel",
            "attempt",
            name="uq_reminder_delivery_occurrence_channel_attempt",
        ),
        Index("idx_reminder_delivery_history_reminder", "reminder_id", "attempted_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    reminder_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("reminders.id", ondelete="CASCADE"), nullable=False
    )
    occurrence_due_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    attempted_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    channel: Mapped[str] = mapped_column(String(16), nullable=False)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False)


class PushSubscription(Base):
    __tablename__ = "push_subscriptions"
    __table_args__ = (
        Index("idx_push_subscriptions_household_active", "household_id", "active"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    household_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("households.id"), nullable=False
    )
    endpoint: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    subscription_json: Mapped[str] = mapped_column(Text, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text)


class AgentConversation(Base):
    __tablename__ = "agent_conversations"
    __table_args__ = (
        CheckConstraint(
            "status IN ('collecting', 'awaiting_confirmation', 'duplicate_warning', 'completed', 'cancelled')",
            name="status",
        ),
        Index("idx_agent_external_work_due", "external_work_at"),
    )

    conversation_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    household_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("households.id"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    draft_json: Mapped[str] = mapped_column(Text, nullable=False)
    original_message: Mapped[str] = mapped_column(Text, nullable=False)
    care_event_id: Mapped[str | None] = mapped_column(String(36))
    external_work_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


class ToolCallRecord(Base):
    __tablename__ = "tool_call_records"
    __table_args__ = (
        CheckConstraint("status IN ('started', 'succeeded', 'failed')", name="status"),
        Index(
            "idx_tool_calls_household_conversation_started",
            "household_id",
            "conversation_id",
            "started_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    household_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("households.id"), nullable=False
    )
    conversation_id: Mapped[str] = mapped_column(String(128), nullable=False)
    tool_name: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    input_fields_json: Mapped[str] = mapped_column(Text, nullable=False)
    output_json: Mapped[str | None] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(String(128))
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class AgentGraphCheckpoint(Base):
    __tablename__ = "agent_graph_checkpoints"
    __table_args__ = (
        Index(
            "idx_agent_graph_checkpoints_household_thread",
            "household_id",
            "thread_id",
            "checkpoint_ns",
            "checkpoint_id",
        ),
    )

    household_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("households.id"), primary_key=True
    )
    thread_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    checkpoint_ns: Mapped[str] = mapped_column(
        String(255), primary_key=True, default=""
    )
    checkpoint_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    parent_checkpoint_id: Mapped[str | None] = mapped_column(String(64))
    checkpoint_type: Mapped[str] = mapped_column(String(32), nullable=False)
    checkpoint_blob: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    metadata_type: Mapped[str] = mapped_column(String(32), nullable=False)
    metadata_blob: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


class AgentGraphThread(Base):
    __tablename__ = "agent_graph_threads"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'paused', 'completed')",
            name="status",
        ),
        Index(
            "idx_agent_graph_threads_retention",
            "household_id",
            "status",
            "completed_at",
        ),
    )

    household_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("households.id"), primary_key=True
    )
    thread_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class AgentGraphWrite(Base):
    __tablename__ = "agent_graph_writes"

    household_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("households.id"), primary_key=True
    )
    thread_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    checkpoint_ns: Mapped[str] = mapped_column(
        String(255), primary_key=True, default=""
    )
    checkpoint_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    task_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    idx: Mapped[int] = mapped_column(Integer, primary_key=True)
    task_path: Mapped[str] = mapped_column(Text, nullable=False, default="")
    channel: Mapped[str] = mapped_column(String(255), nullable=False)
    value_type: Mapped[str] = mapped_column(String(32), nullable=False)
    value_blob: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)


class AgentMemory(Base):
    """Explicit, household-scoped cross-thread memory; never an implicit fact store."""

    __tablename__ = "agent_memories"
    __table_args__ = (
        UniqueConstraint(
            "household_id", "namespace", "memory_key", name="uq_agent_memory_key"
        ),
        Index(
            "idx_agent_memories_household_namespace_updated",
            "household_id",
            "namespace",
            "updated_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    household_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("households.id"), nullable=False
    )
    namespace: Mapped[str] = mapped_column(String(64), nullable=False)
    memory_key: Mapped[str] = mapped_column(String(128), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    tags_json: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    state: Mapped[str] = mapped_column(
        String(24), nullable=False, server_default="active"
    )
    revisions_json: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="[]"
    )
    topic: Mapped[str | None] = mapped_column(String(512))
    preference_value: Mapped[str | None] = mapped_column(String(32))
    dependency: Mapped[str | None] = mapped_column(String(64))


class MemorySuggestion(Base):
    __tablename__ = "memory_suggestions"

    turn_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("agent_conversations.conversation_id", ondelete="CASCADE"),
        primary_key=True,
    )
    household_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("households.id"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    result_json: Mapped[str | None] = mapped_column(Text)


class MemorySettings(Base):
    __tablename__ = "memory_settings"

    household_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("households.id"), primary_key=True
    )
    recall_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    suggestions_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)


class MemoryTombstone(Base):
    __tablename__ = "memory_tombstones"

    household_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("households.id"), primary_key=True
    )
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    content_length: Mapped[int] = mapped_column(Integer, nullable=False)


class KnowledgeDocument(Base):
    __tablename__ = "knowledge_documents"
    __table_args__ = (
        Index(
            "idx_knowledge_documents_household_topic",
            "household_id",
            "topic",
            "species",
        ),
    )

    household_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("households.id"), primary_key=True
    )
    source_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    source_type: Mapped[str] = mapped_column(String(64), nullable=False)
    source_url: Mapped[str | None] = mapped_column(Text)
    topic: Mapped[str] = mapped_column(String(128), nullable=False)
    species: Mapped[str | None] = mapped_column(String(64))
    trust_level: Mapped[str] = mapped_column(String(64), nullable=False)
    verified_at: Mapped[str | None] = mapped_column(String(64))
    content: Mapped[str] = mapped_column(Text, nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    ingested_at: Mapped[str] = mapped_column(String(64), nullable=False)
    ingestion_status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="active"
    )
    security_flags_json: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="[]"
    )


class KnowledgeChunk(Base):
    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["household_id", "source_id"],
            ["knowledge_documents.household_id", "knowledge_documents.source_id"],
            ondelete="CASCADE",
            name="fk_knowledge_chunks_document",
        ),
        Index("idx_knowledge_chunks_household_source", "household_id", "source_id"),
    )

    household_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    chunk_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    source_id: Mapped[str] = mapped_column(String(255), nullable=False)
    heading_path_json: Mapped[str] = mapped_column(Text, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    chunk_metadata_json: Mapped[str | None] = mapped_column(Text)
    embedding_model: Mapped[str | None] = mapped_column(String(255))
    embedding_sha256: Mapped[str | None] = mapped_column(String(64))
    embedding_json: Mapped[str | None] = mapped_column(Text)
