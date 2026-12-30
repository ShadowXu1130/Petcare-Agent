"""Allow explicitly saved memories to expire."""

import sqlalchemy as sa
from alembic import op

revision: str = "0009_memory_expiration"
down_revision: str = "0008_operation_recovery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_memories", sa.Column("expires_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("agent_memories", "expires_at")
