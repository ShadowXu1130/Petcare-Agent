"""Add household memory controls, forget markers, and PostgreSQL isolation."""

import sqlalchemy as sa
from alembic import op

revision: str = "0011_memory_privacy"
down_revision: str = "0010_memory_governance"
branch_labels = None
depends_on = None

TABLES = (
    "agent_memories",
    "memory_suggestions",
    "memory_settings",
    "memory_tombstones",
)


def upgrade() -> None:
    op.create_table(
        "memory_settings",
        sa.Column(
            "household_id",
            sa.String(128),
            sa.ForeignKey("households.id"),
            primary_key=True,
        ),
        sa.Column("recall_enabled", sa.Boolean(), nullable=False),
        sa.Column("suggestions_enabled", sa.Boolean(), nullable=False),
    )
    op.create_table(
        "memory_tombstones",
        sa.Column(
            "household_id",
            sa.String(128),
            sa.ForeignKey("households.id"),
            primary_key=True,
        ),
        sa.Column("digest", sa.String(64), primary_key=True),
        sa.Column("content_length", sa.Integer(), nullable=False),
    )
    if op.get_context().dialect.name == "postgresql":
        for table in TABLES:
            op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
            op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
            predicate = "household_id = nullif(current_setting('petcare.memory_household_id', true), '')"
            op.execute(
                f"CREATE POLICY memory_household ON {table} USING ({predicate}) WITH CHECK ({predicate})"
            )


def downgrade() -> None:
    if op.get_context().dialect.name == "postgresql":
        for table in TABLES:
            op.execute(f"DROP POLICY memory_household ON {table}")
            op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
            op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    op.drop_table("memory_tombstones")
    op.drop_table("memory_settings")
