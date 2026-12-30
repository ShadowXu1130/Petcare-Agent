"""Pet model with names unique within each household."""

from datetime import datetime

from sqlalchemy import ForeignKey, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db.models.base import Base
from backend.app.db.models.types import UTCDateTime


class Pet(Base):
    __tablename__ = "pets"
    __table_args__ = (
        Index(
            "uq_pets_household_name", "household_id", text("lower(name)"), unique=True
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    household_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("households.id", ondelete="RESTRICT"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    species: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), nullable=False, server_default=func.now()
    )
