from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from backend.app.db.repositories.reminder_repository import ReminderRepository
from backend.app.schemas.reminder import ReminderCreate
from backend.app.services.pet_service import PetService


def next_recurring_due(
    *,
    due_at: str | datetime,
    recurrence: str,
    timezone_name: str,
    now: datetime | None = None,
) -> datetime:
    if recurrence not in {"daily", "weekly"}:
        raise ValueError("recurrence must be daily or weekly")
    due = datetime.fromisoformat(due_at) if isinstance(due_at, str) else due_at
    zone = ZoneInfo(timezone_name)
    local_due = due.astimezone(zone)
    interval_days = 1 if recurrence == "daily" else 7
    local_date = local_due.date()
    local_time = local_due.timetz().replace(tzinfo=None)
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)

    while True:
        local_date += timedelta(days=interval_days)
        wall_time = datetime.combine(local_date, local_time)
        candidate = wall_time.replace(tzinfo=zone)
        # If daylight-saving time removes this wall-clock time, shift it forward
        # by the gap. Ambiguous times use fold=0.
        normalized = candidate.astimezone(timezone.utc).astimezone(zone)
        if normalized.replace(tzinfo=None) != wall_time:
            candidate = normalized
        if candidate.astimezone(timezone.utc) > current:
            return candidate.astimezone(timezone.utc)


class ReminderService:
    def __init__(
        self,
        repository: ReminderRepository | None = None,
        pets: PetService | None = None,
    ) -> None:
        self.repository = repository or ReminderRepository()
        self.pets = pets or PetService()

    def create(self, payload: ReminderCreate, *, household_id: str) -> dict:
        pet = self.pets.get_by_name(household_id=household_id, name=payload.pet_name)
        reminder = self.repository.create(
            household_id=household_id,
            pet_id=pet["id"],
            pet_name=pet["name"],
            title=payload.title,
            due_at=payload.due_at,
            recurrence=payload.recurrence,
            timezone_name=payload.timezone,
        )
        return self._with_due_state(reminder)

    def list(
        self,
        *,
        household_id: str,
        pet_name: str | None,
        include_cancelled: bool,
        limit: int,
    ) -> list[dict]:
        reminders = self.repository.list(
            household_id=household_id,
            pet_name=pet_name,
            include_cancelled=include_cancelled,
            limit=limit,
        )
        return [self._with_due_state(reminder) for reminder in reminders]

    def cancel(self, reminder_id: str, *, household_id: str) -> dict | None:
        reminder = self.repository.cancel(reminder_id, household_id=household_id)
        return self._with_due_state(reminder) if reminder else None

    def complete(self, reminder_id: str, *, household_id: str) -> dict | None:
        reminder = self.repository.complete(reminder_id, household_id=household_id)
        return self._with_due_state(reminder) if reminder else None

    def reschedule(
        self,
        reminder_id: str,
        *,
        household_id: str,
        due_at: datetime,
        timezone_name: str | None = None,
    ) -> dict | None:
        if due_at.astimezone(timezone.utc) <= datetime.now(timezone.utc):
            raise ReminderTimeInPast
        reminder = self.repository.reschedule(
            reminder_id,
            household_id=household_id,
            due_at=due_at,
            timezone_name=timezone_name,
        )
        return self._with_due_state(reminder) if reminder else None

    def acknowledge_local_delivery(
        self, reminder_id: str, *, household_id: str
    ) -> bool:
        reminder = self.repository.get(reminder_id, household_id=household_id)
        if reminder is None:
            return False
        next_due_at = None
        if reminder["recurrence"] in {"daily", "weekly"}:
            next_due_at = next_recurring_due(
                due_at=reminder["due_at"],
                recurrence=reminder["recurrence"],
                timezone_name=reminder["timezone"],
            )
        return self.repository.acknowledge_local_delivery(
            reminder_id,
            household_id=household_id,
            occurrence_due_at=reminder["due_at"],
            next_due_at=next_due_at,
        )

    def delivery_history(
        self, reminder_id: str, *, household_id: str, limit: int
    ) -> list[dict] | None:
        return self.repository.delivery_history(
            reminder_id,
            household_id=household_id,
            limit=limit,
        )

    def retry_delivery(self, reminder_id: str, *, household_id: str) -> dict | None:
        reminder = self.repository.retry_delivery(
            reminder_id, household_id=household_id
        )
        return self._with_due_state(reminder) if reminder else None

    def rename(self, reminder_id: str, *, household_id: str, title: str) -> dict | None:
        reminder = self.repository.rename(
            reminder_id, household_id=household_id, title=title
        )
        return self._with_due_state(reminder) if reminder else None

    @staticmethod
    def _with_due_state(reminder: dict) -> dict:
        if reminder["status"] in {"cancelled", "completed"}:
            due_state = reminder["status"]
        else:
            due_at = datetime.fromisoformat(reminder["due_at"])
            due_state = (
                "due"
                if due_at.astimezone(timezone.utc) <= datetime.now(timezone.utc)
                else "upcoming"
            )
        return {**reminder, "due_state": due_state}


class ReminderTimeInPast(Exception):
    """Raised when a reminder is rescheduled for a time that has passed."""
