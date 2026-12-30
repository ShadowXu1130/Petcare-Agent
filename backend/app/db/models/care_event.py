"""Care-event model; every record is scoped to its household and pet."""

from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.schema import conv

from backend.app.db.models.base import Base
from backend.app.db.models.types import UTCDateTime


class CareEvent(Base):
    __tablename__ = "care_events"
    __table_args__ = (
        CheckConstraint(
            "event_type IN ('feeding', 'medication', 'symptom', 'weight', 'appointment', 'other')",
            name=conv("ck_care_events_ck_care_events_event_type"),
        ),
        Index(
            "idx_care_events_household_pet_occurred",
            "household_id",
            "pet_id",
            "occurred_at",
        ),
        Index("idx_care_events_pet_occurred", "pet_name", "occurred_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    household_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("households.id", ondelete="RESTRICT"), nullable=False
    )
    pet_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("pets.id", ondelete="RESTRICT"), nullable=False
    )
    pet_name: Mapped[str] = mapped_column(String(255), nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    quantity: Mapped[str | None] = mapped_column(Text)
    idempotency_key: Mapped[str | None] = mapped_column(String(255), unique=True)
    creation_snapshot: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), nullable=False, server_default=func.now()
    )
