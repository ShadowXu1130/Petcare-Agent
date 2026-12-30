"""Store household-scoped leases and receipts for recoverable reads."""

from alembic import op
import sqlalchemy as sa

revision: str = "0014_resumable_read_tasks"
down_revision: str = "0013_agent_stream_replay"
branch_labels = None
depends_on = None


def upgrade() -> None:
    timestamp = sa.DateTime(timezone=True).with_variant(sa.String(64), "sqlite")
    op.create_table(
        "agent_read_tasks",
        sa.Column(
            "household_id",
            sa.String(128),
            sa.ForeignKey("households.id"),
            primary_key=True,
        ),
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("specialist", sa.String(16), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("result_json", sa.Text()),
        sa.Column("stop_reason", sa.String(40)),
        sa.Column("lease_id", sa.String(32)),
        sa.Column("approving_key_id", sa.String(36)),
        sa.Column("lease_until", timestamp),
        sa.Column("expires_at", timestamp, nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
    )
    op.create_index("idx_agent_read_task_expiry", "agent_read_tasks", ["expires_at"])
    op.create_index("idx_agent_read_task_lease", "agent_read_tasks", ["lease_until"])


def downgrade() -> None:
    op.drop_table("agent_read_tasks")
