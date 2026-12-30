"""Create initial PostgreSQL household, pet, and care-event tables.

Revision ID: 0001_core_pet_tables
Revises:
Create Date: 2026-12-14
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0001_core_pet_tables"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "households",
        sa.Column("id", sa.String(length=128), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_households"),
    )
    op.create_table(
        "pets",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("household_id", sa.String(length=128), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("species", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["household_id"],
            ["households.id"],
            name="fk_pets_household_id_households",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_pets"),
    )
    op.create_index(
        "uq_pets_household_name",
        "pets",
        ["household_id", sa.text("lower(name)")],
        unique=True,
    )
    op.create_table(
        "care_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("household_id", sa.String(length=128), nullable=False),
        sa.Column("pet_id", sa.String(length=36), nullable=False),
        sa.Column("pet_name", sa.String(length=255), nullable=False),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("quantity", sa.Text(), nullable=True),
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "event_type IN ('feeding', 'medication', 'symptom', 'weight', 'appointment', 'other')",
            name="ck_care_events_event_type",
        ),
        sa.ForeignKeyConstraint(
            ["household_id"],
            ["households.id"],
            name="fk_care_events_household_id_households",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["pet_id"],
            ["pets.id"],
            name="fk_care_events_pet_id_pets",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_care_events"),
        sa.UniqueConstraint("idempotency_key", name="uq_care_events_idempotency_key"),
    )
    op.create_index(
        "idx_care_events_household_pet_occurred",
        "care_events",
        ["household_id", "pet_id", "occurred_at"],
    )
    op.create_index(
        "idx_care_events_pet_occurred",
        "care_events",
        ["pet_name", "occurred_at"],
    )


def downgrade() -> None:
    op.drop_index("idx_care_events_pet_occurred", table_name="care_events")
    op.drop_index("idx_care_events_household_pet_occurred", table_name="care_events")
    op.drop_table("care_events")
    op.drop_index("uq_pets_household_name", table_name="pets")
    op.drop_table("pets")
    op.drop_table("households")
