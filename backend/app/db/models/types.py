"""Portable UTC timestamp type for SQLite and PostgreSQL repositories."""

from datetime import datetime, timezone

from sqlalchemy import DateTime, String
from sqlalchemy.types import TypeDecorator


class UTCDateTime(TypeDecorator[datetime]):
    """Use ISO text on SQLite and timezone-aware timestamps on PostgreSQL."""

    impl = DateTime
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "sqlite":
            return dialect.type_descriptor(String(64))
        return dialect.type_descriptor(DateTime(timezone=True))

    def process_bind_param(self, value: datetime | str | None, dialect):
        if value is None:
            return None
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        if dialect.name == "sqlite":
            return value.isoformat()
        else:
            value = value.astimezone(timezone.utc)
        return value

    def process_result_value(self, value: datetime | str | None, dialect):
        if value is None:
            return None
        # Keep SQLite's established ISO string contract, including its offset.
        if dialect.name == "sqlite":
            return value.isoformat() if isinstance(value, datetime) else value
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
