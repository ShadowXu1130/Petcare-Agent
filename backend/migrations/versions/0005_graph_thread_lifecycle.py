"""Track graph thread lifecycle for safe retention cleanup.

Revision ID: 0005_graph_thread_lifecycle
Revises: 0004_agent_graph_checkpoints
Create Date: 2026-12-17
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0005_graph_thread_lifecycle"
down_revision: Union[str, None] = "0004_agent_graph_checkpoints"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "agent_graph_threads",
        sa.Column("household_id", sa.String(length=128), nullable=False),
        sa.Column("thread_id", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('active', 'paused', 'completed')",
            name=op.f("ck_agent_graph_threads_status"),
        ),
        sa.ForeignKeyConstraint(
            ["household_id"],
            ["households.id"],
            name=op.f("fk_agent_graph_threads_household_id_households"),
        ),
        sa.PrimaryKeyConstraint(
            "household_id",
            "thread_id",
            name=op.f("pk_agent_graph_threads"),
        ),
    )
    op.create_index(
        "idx_agent_graph_threads_retention",
        "agent_graph_threads",
        ["household_id", "status", "completed_at"],
    )


def downgrade() -> None:
    op.drop_index("idx_agent_graph_threads_retention", table_name="agent_graph_threads")
    op.drop_table("agent_graph_threads")
