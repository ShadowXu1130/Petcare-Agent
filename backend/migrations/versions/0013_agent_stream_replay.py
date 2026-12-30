"""Add a short-lived journal for replaying public agent stream events."""

import sqlalchemy as sa
from alembic import op

revision: str = "0013_agent_stream_replay"
down_revision: str = "0012_knowledge_chunk_metadata"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_stream_events",
        sa.Column(
            "household_id",
            sa.String(128),
            sa.ForeignKey("households.id"),
            primary_key=True,
        ),
        sa.Column("run_id", sa.String(32), primary_key=True),
        sa.Column("sequence", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(24), nullable=False),
        sa.Column("data_json", sa.Text(), nullable=False),
        sa.Column(
            "expires_at",
            sa.DateTime(timezone=True).with_variant(sa.String(64), "sqlite"),
            nullable=False,
        ),
    )
    op.create_index("idx_agent_stream_expires", "agent_stream_events", ["expires_at"])


def downgrade() -> None:
    op.drop_table("agent_stream_events")
