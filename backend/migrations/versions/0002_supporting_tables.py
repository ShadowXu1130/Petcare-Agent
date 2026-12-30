"""Add API keys, reminders, conversations, audit, and knowledge tables.

Revision ID: 0002_supporting_tables
Revises: 0001_core_pet_tables
Create Date: 2026-12-14
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0002_supporting_tables"
down_revision: Union[str, None] = "0001_core_pet_tables"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "household_api_keys",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("household_id", sa.String(length=128), nullable=False),
        sa.Column("key_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["household_id"],
            ["households.id"],
            name="fk_household_api_keys_household_id_households",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_household_api_keys"),
        sa.UniqueConstraint("key_hash", name="uq_household_api_keys_key_hash"),
    )
    op.create_table(
        "reminders",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("household_id", sa.String(length=128), nullable=False),
        sa.Column("pet_id", sa.String(length=36), nullable=False),
        sa.Column("pet_name", sa.String(length=255), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "recurrence", sa.String(length=16), server_default="none", nullable=False
        ),
        sa.Column(
            "timezone", sa.String(length=64), server_default="UTC", nullable=False
        ),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "delivery_status",
            sa.String(length=16),
            server_default="pending",
            nullable=False,
        ),
        sa.Column(
            "delivery_attempts", sa.Integer(), server_default="0", nullable=False
        ),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivery_claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_delivery_error", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "delivery_status IN ('pending', 'sending', 'delivered', 'failed')",
            name=op.f("ck_reminders_delivery_status"),
        ),
        sa.CheckConstraint(
            "recurrence IN ('none', 'daily', 'weekly')",
            name=op.f("ck_reminders_recurrence"),
        ),
        sa.CheckConstraint(
            "status IN ('scheduled', 'cancelled', 'completed')",
            name=op.f("ck_reminders_status"),
        ),
        sa.ForeignKeyConstraint(
            ["household_id"],
            ["households.id"],
            name="fk_reminders_household_id_households",
        ),
        sa.ForeignKeyConstraint(
            ["pet_id"], ["pets.id"], name="fk_reminders_pet_id_pets"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_reminders"),
    )
    op.create_index(
        "idx_reminders_delivery_due",
        "reminders",
        ["status", "delivery_status", "due_at", "next_attempt_at"],
    )
    op.create_index(
        "idx_reminders_household_due", "reminders", ["household_id", "status", "due_at"]
    )
    op.create_table(
        "reminder_delivery_history",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("reminder_id", sa.String(length=36), nullable=False),
        sa.Column("occurrence_due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("channel", sa.String(length=16), nullable=False),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("detail", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "attempt >= 0",
            name=op.f("ck_reminder_delivery_history_attempt_nonnegative"),
        ),
        sa.CheckConstraint(
            "channel IN ('web_push', 'browser')",
            name=op.f("ck_reminder_delivery_history_channel"),
        ),
        sa.CheckConstraint(
            "outcome IN ('success', 'failure')",
            name=op.f("ck_reminder_delivery_history_outcome"),
        ),
        sa.ForeignKeyConstraint(
            ["reminder_id"],
            ["reminders.id"],
            name="fk_reminder_delivery_history_reminder_id_reminders",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_reminder_delivery_history"),
        sa.UniqueConstraint(
            "reminder_id",
            "occurrence_due_at",
            "channel",
            "attempt",
            name="uq_reminder_delivery_occurrence_channel_attempt",
        ),
    )
    op.create_index(
        "idx_reminder_delivery_history_reminder",
        "reminder_delivery_history",
        ["reminder_id", "attempted_at"],
    )
    op.create_table(
        "push_subscriptions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("household_id", sa.String(length=128), nullable=False),
        sa.Column("endpoint", sa.Text(), nullable=False),
        sa.Column("subscription_json", sa.Text(), nullable=False),
        sa.Column(
            "active", sa.Boolean(), server_default=sa.text("true"), nullable=False
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["household_id"],
            ["households.id"],
            name="fk_push_subscriptions_household_id_households",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_push_subscriptions"),
        sa.UniqueConstraint("endpoint", name="uq_push_subscriptions_endpoint"),
    )
    op.create_index(
        "idx_push_subscriptions_household_active",
        "push_subscriptions",
        ["household_id", "active"],
    )
    op.create_table(
        "agent_conversations",
        sa.Column("conversation_id", sa.String(length=36), nullable=False),
        sa.Column("household_id", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("draft_json", sa.Text(), nullable=False),
        sa.Column("original_message", sa.Text(), nullable=False),
        sa.Column("care_event_id", sa.String(length=36), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('collecting', 'awaiting_confirmation', 'duplicate_warning', 'completed', 'cancelled')",
            name=op.f("ck_agent_conversations_status"),
        ),
        sa.ForeignKeyConstraint(
            ["household_id"],
            ["households.id"],
            name="fk_agent_conversations_household_id_households",
        ),
        sa.PrimaryKeyConstraint("conversation_id", name="pk_agent_conversations"),
    )
    op.create_table(
        "tool_call_records",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("household_id", sa.String(length=128), nullable=False),
        sa.Column("conversation_id", sa.String(length=36), nullable=False),
        sa.Column("tool_name", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("input_fields_json", sa.Text(), nullable=False),
        sa.Column("output_json", sa.Text(), nullable=True),
        sa.Column("error_code", sa.String(length=128), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('started', 'succeeded', 'failed')",
            name=op.f("ck_tool_call_records_status"),
        ),
        sa.ForeignKeyConstraint(
            ["household_id"],
            ["households.id"],
            name="fk_tool_call_records_household_id_households",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_tool_call_records"),
    )
    op.create_index(
        "idx_tool_calls_household_conversation_started",
        "tool_call_records",
        ["household_id", "conversation_id", "started_at"],
    )
    op.create_table(
        "knowledge_documents",
        sa.Column("household_id", sa.String(length=128), nullable=False),
        sa.Column("source_id", sa.String(length=255), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("source_type", sa.String(length=64), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("topic", sa.String(length=128), nullable=False),
        sa.Column("species", sa.String(length=64), nullable=True),
        sa.Column("trust_level", sa.String(length=64), nullable=False),
        sa.Column("verified_at", sa.String(length=64), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("ingested_at", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(
            ["household_id"],
            ["households.id"],
            name="fk_knowledge_documents_household_id_households",
        ),
        sa.PrimaryKeyConstraint(
            "household_id", "source_id", name="pk_knowledge_documents"
        ),
    )
    op.create_index(
        "idx_knowledge_documents_household_topic",
        "knowledge_documents",
        ["household_id", "topic", "species"],
    )
    op.create_table(
        "knowledge_chunks",
        sa.Column("household_id", sa.String(length=128), nullable=False),
        sa.Column("chunk_id", sa.String(length=255), nullable=False),
        sa.Column("source_id", sa.String(length=255), nullable=False),
        sa.Column("heading_path_json", sa.Text(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["household_id", "source_id"],
            ["knowledge_documents.household_id", "knowledge_documents.source_id"],
            name="fk_knowledge_chunks_document",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("household_id", "chunk_id", name="pk_knowledge_chunks"),
    )
    op.create_index(
        "idx_knowledge_chunks_household_source",
        "knowledge_chunks",
        ["household_id", "source_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "idx_knowledge_chunks_household_source", table_name="knowledge_chunks"
    )
    op.drop_table("knowledge_chunks")
    op.drop_index(
        "idx_knowledge_documents_household_topic", table_name="knowledge_documents"
    )
    op.drop_table("knowledge_documents")
    op.drop_index(
        "idx_tool_calls_household_conversation_started", table_name="tool_call_records"
    )
    op.drop_table("tool_call_records")
    op.drop_table("agent_conversations")
    op.drop_index(
        "idx_push_subscriptions_household_active", table_name="push_subscriptions"
    )
    op.drop_table("push_subscriptions")
    op.drop_index(
        "idx_reminder_delivery_history_reminder", table_name="reminder_delivery_history"
    )
    op.drop_table("reminder_delivery_history")
    op.drop_index("idx_reminders_delivery_due", table_name="reminders")
    op.drop_index("idx_reminders_household_due", table_name="reminders")
    op.drop_table("reminders")
    op.drop_table("household_api_keys")
