"""Add durable LangGraph checkpoints and pending writes.

Revision ID: 0004_agent_graph_checkpoints
Revises: 0003_widen_tool_conversation_id
Create Date: 2026-12-17
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0004_agent_graph_checkpoints"
down_revision: Union[str, None] = "0003_widen_tool_conversation_id"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "agent_graph_checkpoints",
        sa.Column("household_id", sa.String(length=128), nullable=False),
        sa.Column("thread_id", sa.String(length=128), nullable=False),
        sa.Column("checkpoint_ns", sa.String(length=255), nullable=False),
        sa.Column("checkpoint_id", sa.String(length=64), nullable=False),
        sa.Column("parent_checkpoint_id", sa.String(length=64), nullable=True),
        sa.Column("checkpoint_type", sa.String(length=32), nullable=False),
        sa.Column("checkpoint_blob", sa.LargeBinary(), nullable=False),
        sa.Column("metadata_type", sa.String(length=32), nullable=False),
        sa.Column("metadata_blob", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["household_id"],
            ["households.id"],
            name="fk_agent_graph_checkpoints_household_id_households",
        ),
        sa.PrimaryKeyConstraint(
            "household_id",
            "thread_id",
            "checkpoint_ns",
            "checkpoint_id",
            name="pk_agent_graph_checkpoints",
        ),
    )
    op.create_index(
        "idx_agent_graph_checkpoints_household_thread",
        "agent_graph_checkpoints",
        ["household_id", "thread_id", "checkpoint_ns", "checkpoint_id"],
    )
    op.create_table(
        "agent_graph_writes",
        sa.Column("household_id", sa.String(length=128), nullable=False),
        sa.Column("thread_id", sa.String(length=128), nullable=False),
        sa.Column("checkpoint_ns", sa.String(length=255), nullable=False),
        sa.Column("checkpoint_id", sa.String(length=64), nullable=False),
        sa.Column("task_id", sa.String(length=64), nullable=False),
        sa.Column("idx", sa.Integer(), nullable=False),
        sa.Column("task_path", sa.Text(), nullable=False),
        sa.Column("channel", sa.String(length=255), nullable=False),
        sa.Column("value_type", sa.String(length=32), nullable=False),
        sa.Column("value_blob", sa.LargeBinary(), nullable=False),
        sa.ForeignKeyConstraint(
            ["household_id"],
            ["households.id"],
            name="fk_agent_graph_writes_household_id_households",
        ),
        sa.PrimaryKeyConstraint(
            "household_id",
            "thread_id",
            "checkpoint_ns",
            "checkpoint_id",
            "task_id",
            "idx",
            name="pk_agent_graph_writes",
        ),
    )


def downgrade() -> None:
    op.drop_table("agent_graph_writes")
    op.drop_index(
        "idx_agent_graph_checkpoints_household_thread",
        table_name="agent_graph_checkpoints",
    )
    op.drop_table("agent_graph_checkpoints")
