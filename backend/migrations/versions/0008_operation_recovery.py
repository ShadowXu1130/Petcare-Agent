"""Preserve care idempotency snapshots and schedule external operation recovery."""

import sqlalchemy as sa
from alembic import op

revision: str = "0008_operation_recovery"
down_revision: str = "0007_retrieval_hardening"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("care_events", sa.Column("creation_snapshot", sa.Text()))
    op.add_column(
        "agent_conversations",
        sa.Column("external_work_at", sa.DateTime(timezone=True)),
    )
    op.create_index(
        "idx_agent_external_work_due", "agent_conversations", ["external_work_at"]
    )

    op.execute(
        sa.text("""
        UPDATE agent_conversations
        SET external_work_at = updated_at + INTERVAL '90 seconds'
        WHERE status = 'awaiting_confirmation' AND (
            draft_json::jsonb ->> 'delivery_status' = 'submitting'
            OR draft_json::jsonb ->> 'google_approval_started' = 'true'
        )
    """)
    )


def downgrade() -> None:
    op.drop_index("idx_agent_external_work_due", table_name="agent_conversations")
    op.drop_column("agent_conversations", "external_work_at")
    op.drop_column("care_events", "creation_snapshot")
