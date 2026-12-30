from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from backend.app.db.database import repository_connect
from backend.app.db.models import (
    PushSubscription,
    Reminder,
    ReminderDeliveryHistory,
)


class ReminderRepository:
    def create(
        self,
        *,
        household_id: str,
        pet_id: str,
        pet_name: str,
        title: str,
        due_at: datetime,
        recurrence: str = "none",
        timezone_name: str = "UTC",
    ) -> dict:
        reminder = {
            "id": str(uuid4()),
            "household_id": household_id,
            "pet_id": pet_id,
            "pet_name": pet_name,
            "title": title,
            "due_at": _utc(due_at),
            "recurrence": recurrence,
            "timezone": timezone_name,
            "status": "scheduled",
            "created_at": datetime.now(timezone.utc),
            "cancelled_at": None,
        }
        with repository_connect() as connection:
            connection.execute(Reminder.__table__.insert().values(**reminder))
        return _public_record(reminder)

    def list(
        self,
        *,
        household_id: str,
        pet_name: str | None,
        include_cancelled: bool,
        limit: int,
    ) -> list[dict]:
        conditions = [Reminder.household_id == household_id]
        if pet_name:
            from sqlalchemy import func

            conditions.append(func.lower(Reminder.pet_name) == pet_name.lower())
        if not include_cancelled:
            conditions.append(Reminder.status == "scheduled")
        with repository_connect() as connection:
            rows = (
                connection.execute(
                    select(Reminder.__table__)
                    .where(*conditions)
                    .order_by(Reminder.due_at.asc(), Reminder.created_at.asc())
                    .limit(limit)
                )
                .mappings()
                .all()
            )
        return [_public_record(dict(row)) for row in rows]

    def cancel(self, reminder_id: str, *, household_id: str) -> dict | None:
        with repository_connect() as connection:
            connection.execute(
                update(Reminder)
                .where(
                    Reminder.id == reminder_id,
                    Reminder.household_id == household_id,
                    Reminder.status == "scheduled",
                )
                .values(status="cancelled", cancelled_at=datetime.now(timezone.utc))
            )
            row = (
                connection.execute(
                    select(Reminder.__table__).where(
                        Reminder.id == reminder_id,
                        Reminder.household_id == household_id,
                    )
                )
                .mappings()
                .first()
            )
        return _public_record(dict(row)) if row else None

    def complete(self, reminder_id: str, *, household_id: str) -> dict | None:
        with repository_connect() as connection:
            changed = connection.execute(
                update(Reminder)
                .where(
                    Reminder.id == reminder_id,
                    Reminder.household_id == household_id,
                    Reminder.status == "scheduled",
                    Reminder.delivery_status != "sending",
                )
                .values(status="completed", completed_at=datetime.now(timezone.utc))
            ).rowcount
            if not changed:
                return None
            row = (
                connection.execute(
                    select(Reminder.__table__).where(Reminder.id == reminder_id)
                )
                .mappings()
                .first()
            )
        return _public_record(dict(row)) if row else None

    def reschedule(
        self,
        reminder_id: str,
        *,
        household_id: str,
        due_at: datetime,
        timezone_name: str | None = None,
    ) -> dict | None:
        with repository_connect() as connection:
            values = {
                "due_at": _utc(due_at),
                "delivery_status": "pending",
                "delivery_attempts": 0,
                "delivery_claimed_at": None,
                "next_attempt_at": None,
                "delivered_at": None,
                "last_delivery_error": None,
            }
            if timezone_name is not None:
                values["timezone"] = timezone_name
            changed = connection.execute(
                update(Reminder)
                .where(
                    Reminder.id == reminder_id,
                    Reminder.household_id == household_id,
                    Reminder.status == "scheduled",
                    Reminder.delivery_status.in_(("pending", "failed")),
                )
                .values(**values)
            ).rowcount
            if not changed:
                return None
            row = (
                connection.execute(
                    select(Reminder.__table__).where(Reminder.id == reminder_id)
                )
                .mappings()
                .first()
            )
        return _public_record(dict(row)) if row else None

    def retry_delivery(self, reminder_id: str, *, household_id: str) -> dict | None:
        now = datetime.now(timezone.utc)
        with repository_connect() as connection:
            changed = connection.execute(
                update(Reminder)
                .where(
                    Reminder.id == reminder_id,
                    Reminder.household_id == household_id,
                    Reminder.status == "scheduled",
                    Reminder.delivery_status == "failed",
                    Reminder.due_at <= now,
                )
                .values(
                    delivery_status="pending",
                    delivery_attempts=0,
                    delivery_claimed_at=None,
                    next_attempt_at=None,
                    delivered_at=None,
                    last_delivery_error=None,
                )
            ).rowcount
            if not changed:
                return None
            row = (
                connection.execute(
                    select(Reminder.__table__).where(Reminder.id == reminder_id)
                )
                .mappings()
                .first()
            )
        return _public_record(dict(row)) if row else None

    def rename(self, reminder_id: str, *, household_id: str, title: str) -> dict | None:
        with repository_connect() as connection:
            changed = connection.execute(
                update(Reminder)
                .where(
                    Reminder.id == reminder_id,
                    Reminder.household_id == household_id,
                    Reminder.status == "scheduled",
                    Reminder.delivery_status.in_(("pending", "failed")),
                )
                .values(title=title)
            ).rowcount
            if not changed:
                return None
            row = (
                connection.execute(
                    select(Reminder.__table__).where(Reminder.id == reminder_id)
                )
                .mappings()
                .first()
            )
        return _public_record(dict(row)) if row else None

    def upsert_push_subscription(
        self, *, household_id: str, endpoint: str, subscription_json: str
    ) -> bool:
        now = datetime.now(timezone.utc)
        statement_values = {
            "id": str(uuid4()),
            "household_id": household_id,
            "endpoint": endpoint,
            "subscription_json": subscription_json,
            "active": True,
            "created_at": now,
            "updated_at": now,
            "last_error": None,
        }
        with repository_connect() as connection:
            insert_statement = _dialect_insert(connection, PushSubscription)
            connection.execute(
                insert_statement.values(**statement_values).on_conflict_do_update(
                    index_elements=[PushSubscription.endpoint],
                    set_={
                        "household_id": insert_statement.excluded.household_id,
                        "subscription_json": insert_statement.excluded.subscription_json,
                        "active": True,
                        "updated_at": insert_statement.excluded.updated_at,
                        "last_error": None,
                    },
                    where=(
                        PushSubscription.household_id
                        == insert_statement.excluded.household_id
                    ),
                )
            )
            succeeded = (
                connection.execute(
                    select(PushSubscription.id).where(
                        PushSubscription.endpoint == endpoint,
                        PushSubscription.household_id == household_id,
                    )
                ).scalar_one_or_none()
                is not None
            )
            if succeeded:
                connection.execute(
                    update(Reminder)
                    .where(
                        Reminder.household_id == household_id,
                        Reminder.status == "scheduled",
                        Reminder.delivery_status == "pending",
                        Reminder.due_at <= now,
                    )
                    .values(next_attempt_at=None)
                )
        return succeeded

    def push_subscriptions(self, *, household_id: str) -> list[dict]:
        with repository_connect() as connection:
            rows = (
                connection.execute(
                    select(PushSubscription.__table__).where(
                        PushSubscription.household_id == household_id,
                        PushSubscription.active.is_(True),
                    )
                )
                .mappings()
                .all()
            )
        return [_public_record(dict(row)) for row in rows]

    def deactivate_push_subscription(
        self, endpoint: str, *, error: str | None = None
    ) -> None:
        with repository_connect() as connection:
            connection.execute(
                update(PushSubscription)
                .where(PushSubscription.endpoint == endpoint)
                .values(
                    active=False,
                    last_error=error,
                    updated_at=datetime.now(timezone.utc),
                )
            )

    def remove_push_subscription(self, endpoint: str, *, household_id: str) -> None:
        with repository_connect() as connection:
            connection.execute(
                update(PushSubscription)
                .where(
                    PushSubscription.endpoint == endpoint,
                    PushSubscription.household_id == household_id,
                )
                .values(active=False, updated_at=datetime.now(timezone.utc))
            )

    def get(self, reminder_id: str, *, household_id: str) -> dict | None:
        with repository_connect() as connection:
            row = (
                connection.execute(
                    select(Reminder.__table__).where(
                        Reminder.id == reminder_id,
                        Reminder.household_id == household_id,
                    )
                )
                .mappings()
                .first()
            )
        return _public_record(dict(row)) if row else None

    def delivery_history(
        self,
        reminder_id: str,
        *,
        household_id: str,
        limit: int,
    ) -> list[dict] | None:
        with repository_connect() as connection:
            reminder = connection.execute(
                select(Reminder.id).where(
                    Reminder.id == reminder_id,
                    Reminder.household_id == household_id,
                )
            ).first()
            if reminder is None:
                return None
            rows = (
                connection.execute(
                    select(ReminderDeliveryHistory.__table__)
                    .where(ReminderDeliveryHistory.reminder_id == reminder_id)
                    .order_by(
                        ReminderDeliveryHistory.attempted_at.desc(),
                        ReminderDeliveryHistory.attempt.desc(),
                    )
                    .limit(limit)
                )
                .mappings()
                .all()
            )
        return [_public_record(dict(row)) for row in rows]

    def acknowledge_local_delivery(
        self,
        reminder_id: str,
        *,
        household_id: str,
        occurrence_due_at: str,
        next_due_at: datetime | None = None,
    ) -> bool:
        now = datetime.now(timezone.utc)
        occurrence = _parse_datetime(occurrence_due_at)
        with repository_connect() as connection:
            if next_due_at is not None:
                changed = connection.execute(
                    update(Reminder)
                    .where(
                        Reminder.id == reminder_id,
                        Reminder.household_id == household_id,
                        Reminder.status == "scheduled",
                        Reminder.recurrence.in_(("daily", "weekly")),
                        Reminder.delivery_status.in_(("pending", "failed")),
                        Reminder.due_at == occurrence,
                        Reminder.due_at <= now,
                    )
                    .values(
                        due_at=_utc(next_due_at),
                        delivery_status="pending",
                        delivery_attempts=0,
                        delivery_claimed_at=None,
                        next_attempt_at=None,
                        delivered_at=None,
                        last_delivered_at=now,
                        last_delivery_error=None,
                    )
                ).rowcount
                if changed:
                    self._insert_delivery_history(
                        connection,
                        reminder_id=reminder_id,
                        occurrence_due_at=occurrence,
                        attempted_at=now,
                        channel="browser",
                        outcome="success",
                        attempt=0,
                        detail="浏览器已接受本地通知。",
                    )
            else:
                changed = connection.execute(
                    update(Reminder)
                    .where(
                        Reminder.id == reminder_id,
                        Reminder.household_id == household_id,
                        Reminder.status == "scheduled",
                        Reminder.delivery_status == "pending",
                        Reminder.due_at == occurrence,
                        Reminder.due_at <= now,
                    )
                    .values(
                        delivery_status="delivered",
                        delivered_at=now,
                        last_delivered_at=now,
                        last_delivery_error=None,
                    )
                ).rowcount
                if changed:
                    self._insert_delivery_history(
                        connection,
                        reminder_id=reminder_id,
                        occurrence_due_at=occurrence,
                        attempted_at=now,
                        channel="browser",
                        outcome="success",
                        attempt=0,
                        detail="浏览器已接受本地通知。",
                    )
        return changed > 0

    def advance_recurring_delivery(
        self,
        reminder_id: str,
        *,
        next_due_at: datetime,
        occurrence_due_at: str,
        attempt: int,
        detail: str,
    ) -> bool:
        now = datetime.now(timezone.utc)
        with repository_connect() as connection:
            changed = connection.execute(
                update(Reminder)
                .where(
                    Reminder.id == reminder_id,
                    Reminder.status == "scheduled",
                    Reminder.recurrence.in_(("daily", "weekly")),
                    Reminder.delivery_status == "sending",
                )
                .values(
                    due_at=_utc(next_due_at),
                    delivery_status="pending",
                    delivery_attempts=0,
                    delivery_claimed_at=None,
                    next_attempt_at=None,
                    delivered_at=None,
                    last_delivered_at=now,
                    last_delivery_error=None,
                )
            ).rowcount
            if changed:
                self._insert_delivery_history(
                    connection,
                    reminder_id=reminder_id,
                    occurrence_due_at=_parse_datetime(occurrence_due_at),
                    attempted_at=now,
                    channel="web_push",
                    outcome="success",
                    attempt=attempt,
                    detail=detail,
                )
        return changed > 0

    def claim_due(self, *, now: datetime, limit: int = 20) -> list[dict]:
        now = _utc(now)
        stale_before = now - timedelta(minutes=5)
        claimed: list[dict] = []
        with repository_connect() as connection:
            connection.execute(
                update(Reminder)
                .where(
                    Reminder.delivery_status == "sending",
                    Reminder.delivery_claimed_at < stale_before,
                )
                .values(delivery_status="pending", delivery_claimed_at=None)
            )
            due = (
                connection.execute(
                    select(Reminder.id)
                    .where(
                        Reminder.status == "scheduled",
                        Reminder.delivery_status == "pending",
                        Reminder.due_at <= now,
                        or_(
                            Reminder.next_attempt_at.is_(None),
                            Reminder.next_attempt_at <= now,
                        ),
                    )
                    .order_by(Reminder.due_at.asc())
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
                .scalars()
                .all()
            )
            for reminder_id in due:
                result = connection.execute(
                    update(Reminder)
                    .where(
                        Reminder.id == reminder_id,
                        Reminder.status == "scheduled",
                        Reminder.delivery_status == "pending",
                    )
                    .values(
                        delivery_status="sending",
                        delivery_attempts=Reminder.delivery_attempts + 1,
                        delivery_claimed_at=now,
                    )
                )
                if result.rowcount:
                    row = (
                        connection.execute(
                            select(Reminder.__table__).where(Reminder.id == reminder_id)
                        )
                        .mappings()
                        .first()
                    )
                    if row:
                        claimed.append(_public_record(dict(row)))
        return claimed

    def mark_delivery(
        self,
        reminder_id: str,
        *,
        delivered: bool,
        error: str | None = None,
        next_attempt_at: datetime | None = None,
        occurrence_due_at: str | None = None,
        attempt: int | None = None,
        detail: str | None = None,
    ) -> None:
        now = datetime.now(timezone.utc)
        if delivered:
            values = {
                "delivery_status": "delivered",
                "delivered_at": now,
                "last_delivered_at": now,
                "delivery_claimed_at": None,
                "last_delivery_error": None,
                "next_attempt_at": None,
            }
        else:
            values = {
                "delivery_status": "failed" if next_attempt_at is None else "pending",
                "delivered_at": None,
                "delivery_claimed_at": None,
                "last_delivery_error": error[:1000]
                if error
                else "Push delivery failed",
                "next_attempt_at": _utc(next_attempt_at) if next_attempt_at else None,
            }
        with repository_connect() as connection:
            connection.execute(
                update(Reminder).where(Reminder.id == reminder_id).values(**values)
            )
            if occurrence_due_at is not None and attempt is not None and detail:
                self._insert_delivery_history(
                    connection,
                    reminder_id=reminder_id,
                    occurrence_due_at=_parse_datetime(occurrence_due_at),
                    attempted_at=now,
                    channel="web_push",
                    outcome="success" if delivered else "failure",
                    attempt=attempt,
                    detail=detail,
                )

    @staticmethod
    def _insert_delivery_history(
        connection,
        *,
        reminder_id: str,
        occurrence_due_at: datetime,
        attempted_at: datetime,
        channel: str,
        outcome: str,
        attempt: int,
        detail: str,
    ) -> None:
        insert_statement = _dialect_insert(connection, ReminderDeliveryHistory)
        connection.execute(
            insert_statement.values(
                id=str(uuid4()),
                reminder_id=reminder_id,
                occurrence_due_at=occurrence_due_at,
                attempted_at=attempted_at,
                channel=channel,
                outcome=outcome,
                attempt=attempt,
                detail=detail[:500],
            ).on_conflict_do_nothing(
                index_elements=[
                    ReminderDeliveryHistory.reminder_id,
                    ReminderDeliveryHistory.occurrence_due_at,
                    ReminderDeliveryHistory.channel,
                    ReminderDeliveryHistory.attempt,
                ]
            )
        )


def _dialect_insert(connection, model):
    return (
        pg_insert(model)
        if connection.dialect.name == "postgresql"
        else sqlite_insert(model)
    )


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _parse_datetime(value: str | datetime) -> datetime:
    return _utc(datetime.fromisoformat(value) if isinstance(value, str) else value)


def _public_record(record: dict) -> dict:
    for key, value in record.items():
        if isinstance(value, datetime):
            record[key] = value.isoformat()
    return record
