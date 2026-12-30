"""Add explicit household-scoped long-term memories.

Revision ID: 0006_agent_memories
Revises: 0005_graph_thread_lifecycle
Create Date: 2026-12-23
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0006_agent_memories"
down_revision: Union[str, None] = "0005_graph_thread_lifecycle"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "agent_memories",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("household_id", sa.String(length=128), nullable=False),
        sa.Column("namespace", sa.String(length=64), nullable=False),
        sa.Column("memory_key", sa.String(length=128), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("tags_json", sa.Text(), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["household_id"],
            ["households.id"],
            name=op.f("fk_agent_memories_household_id_households"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_memories")),
        sa.UniqueConstraint(
            "household_id",
            "namespace",
            "memory_key",
            name="uq_agent_memory_key",
        ),
    )
    op.create_index(
        "idx_agent_memories_household_namespace_updated",
        "agent_memories",
        ["household_id", "namespace", "updated_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "idx_agent_memories_household_namespace_updated",
        table_name="agent_memories",
    )
    op.drop_table("agent_memories")
