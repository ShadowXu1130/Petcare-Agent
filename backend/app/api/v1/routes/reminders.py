import json
import logging
import os
from datetime import datetime, timezone
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, status

from backend.app.core.security import get_household_id
from backend.app.db.repositories.reminder_repository import ReminderRepository
from backend.app.schemas.reminder import (
    PushSubscriptionCreate,
    PushSubscriptionDelete,
    ReminderDeliveryRead,
    ReminderCreate,
    ReminderRead,
    ReminderRename,
    ReminderReschedule,
)
from backend.app.services.pet_service import PetNotFound
from backend.app.services.reminder_service import ReminderService, ReminderTimeInPast
from backend.app.workers.reminder_worker import _send, vapid_configured

router = APIRouter()
service = ReminderService()
repository = ReminderRepository()
logger = logging.getLogger(__name__)


@router.get("/push-config")
def push_config(household_id: str = Depends(get_household_id)) -> dict[str, object]:
    del household_id
    public_key = os.getenv("PETCARE_VAPID_PUBLIC_KEY", "").strip()
    return {
        "enabled": bool(public_key and vapid_configured()),
        "vapid_public_key": public_key or None,
    }


@router.post("/push-subscriptions", status_code=status.HTTP_204_NO_CONTENT)
def save_push_subscription(
    payload: PushSubscriptionCreate,
    household_id: str = Depends(get_household_id),
) -> None:
    if not os.getenv("PETCARE_VAPID_PUBLIC_KEY", "").strip() or not vapid_configured():
        raise HTTPException(
            status_code=503, detail="Web Push is not configured on this server."
        )
    saved = repository.upsert_push_subscription(
        household_id=household_id,
        endpoint=payload.endpoint,
        subscription_json=json.dumps(payload.model_dump(), separators=(",", ":")),
    )
    if not saved:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This browser subscription is already registered to another household.",
        )


@router.delete("/push-subscriptions", status_code=status.HTTP_204_NO_CONTENT)
def remove_push_subscription(
    payload: PushSubscriptionDelete,
    household_id: str = Depends(get_household_id),
) -> None:
    repository.remove_push_subscription(payload.endpoint, household_id=household_id)


@router.post("/push-subscriptions/test")
def send_push_test(household_id: str = Depends(get_household_id)) -> dict[str, str]:
    if not vapid_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Web Push is not configured on this server.",
        )
    subscriptions = repository.push_subscriptions(household_id=household_id)
    if not subscriptions:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="No active browser push subscription. Enable background reminders first.",
        )

    message = {
        "id": f"test-{uuid4()}",
        "pet_name": "PetCare Agent",
        "title": "Web Push 链路测试",
        # _send formats due_at as an ISO timestamp for the notification body.
        "due_at": datetime.now(timezone.utc).isoformat(),
        "timezone": "UTC",
    }
    failures: list[str] = []
    for subscription in subscriptions:
        try:
            _send(subscription, message)
        except Exception as exc:
            logger.exception("Web Push test failed for a household subscription")
            failures.append(type(exc).__name__)
    if failures:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Push service rejected the test notification ({', '.join(failures)}).",
        )
    return {
        "status": "accepted",
        "message": "Push service accepted the test notification.",
    }


@router.post("/{reminder_id}/ack", status_code=status.HTTP_204_NO_CONTENT)
def acknowledge_local_reminder(
    reminder_id: UUID,
    household_id: str = Depends(get_household_id),
) -> None:
    service.acknowledge_local_delivery(str(reminder_id), household_id=household_id)


@router.post("", response_model=ReminderRead, status_code=status.HTTP_201_CREATED)
def create_reminder(
    payload: ReminderCreate,
    household_id: str = Depends(get_household_id),
) -> ReminderRead:
    try:
        reminder = service.create(payload, household_id=household_id)
    except PetNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Pet '{exc}' is not registered. Create the pet profile first.",
        ) from exc
    return ReminderRead(**reminder)


@router.get("", response_model=list[ReminderRead])
def list_reminders(
    pet_name: str | None = Query(default=None, min_length=1, max_length=100),
    include_cancelled: bool = False,
    limit: int = Query(default=50, ge=1, le=100),
    household_id: str = Depends(get_household_id),
) -> list[ReminderRead]:
    reminders = service.list(
        household_id=household_id,
        pet_name=pet_name,
        include_cancelled=include_cancelled,
        limit=limit,
    )
    return [ReminderRead(**reminder) for reminder in reminders]


@router.get("/{reminder_id}/history", response_model=list[ReminderDeliveryRead])
def reminder_delivery_history(
    reminder_id: UUID,
    limit: int = Query(default=20, ge=1, le=100),
    household_id: str = Depends(get_household_id),
) -> list[ReminderDeliveryRead]:
    history = service.delivery_history(
        str(reminder_id), household_id=household_id, limit=limit
    )
    if history is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Reminder not found in the current household.",
        )
    return [ReminderDeliveryRead(**entry) for entry in history]


@router.post("/{reminder_id}/cancel", response_model=ReminderRead)
def cancel_reminder(
    reminder_id: UUID,
    household_id: str = Depends(get_household_id),
) -> ReminderRead:
    reminder = service.cancel(str(reminder_id), household_id=household_id)
    if reminder is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Reminder not found in the current household.",
        )
    return ReminderRead(**reminder)


@router.post("/{reminder_id}/complete", response_model=ReminderRead)
def complete_reminder(
    reminder_id: UUID,
    household_id: str = Depends(get_household_id),
) -> ReminderRead:
    reminder = service.complete(str(reminder_id), household_id=household_id)
    if reminder is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Reminder is unavailable or is currently being delivered.",
        )
    return ReminderRead(**reminder)


@router.post("/{reminder_id}/retry", response_model=ReminderRead)
def retry_reminder_delivery(
    reminder_id: UUID,
    household_id: str = Depends(get_household_id),
) -> ReminderRead:
    reminder = service.retry_delivery(str(reminder_id), household_id=household_id)
    if reminder is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Reminder is not due with a final delivery failure.",
        )
    return ReminderRead(**reminder)


@router.patch("/{reminder_id}", response_model=ReminderRead)
def reschedule_reminder(
    reminder_id: UUID,
    payload: ReminderReschedule,
    household_id: str = Depends(get_household_id),
) -> ReminderRead:
    try:
        reminder = service.reschedule(
            str(reminder_id),
            household_id=household_id,
            due_at=payload.due_at,
            timezone_name=payload.timezone,
        )
    except ReminderTimeInPast as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="due_at must be in the future.",
        ) from exc
    if reminder is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Reminder is unavailable or has already been delivered.",
        )
    return ReminderRead(**reminder)


@router.patch("/{reminder_id}/title", response_model=ReminderRead)
def rename_reminder(
    reminder_id: UUID,
    payload: ReminderRename,
    household_id: str = Depends(get_household_id),
) -> ReminderRead:
    reminder = service.rename(
        str(reminder_id), household_id=household_id, title=payload.title
    )
    if reminder is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Reminder is unavailable or has already been delivered.",
        )
    return ReminderRead(**reminder)
