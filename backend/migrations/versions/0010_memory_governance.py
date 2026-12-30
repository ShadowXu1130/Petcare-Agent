"""Add versioned memories and durable review candidates."""

import sqlalchemy as sa
from alembic import op

revision: str = "0010_memory_governance"
down_revision: str = "0009_memory_expiration"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for column in (
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("state", sa.String(24), nullable=False, server_default="active"),
        sa.Column("revisions_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("topic", sa.String(512)),
        sa.Column("preference_value", sa.String(32)),
        sa.Column("dependency", sa.String(64)),
    ):
        op.add_column("agent_memories", column)
    op.create_table(
        "memory_suggestions",
        sa.Column(
            "turn_id",
            sa.String(36),
            sa.ForeignKey("agent_conversations.conversation_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "household_id",
            sa.String(128),
            sa.ForeignKey("households.id"),
            nullable=False,
        ),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("result_json", sa.Text()),
    )
    op.create_index("ix_memory_suggestions_status", "memory_suggestions", ["status"])


def downgrade() -> None:
    op.drop_table("memory_suggestions")
    for name in (
        "dependency",
        "preference_value",
        "topic",
        "revisions_json",
        "state",
        "version",
    ):
        op.drop_column("agent_memories", name)
