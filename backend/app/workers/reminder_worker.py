"""Persistent reminder delivery loop backed by Web Push."""

import asyncio
import json
import logging
import os
from time import monotonic
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from backend.app.db.database import initialize_database, repository_engine
from backend.app.db.repositories.reminder_repository import ReminderRepository
from backend.app.observability.events import log_event
from backend.app.schemas.reminder import safe_delivery_error
from backend.app.services.reminder_service import next_recurring_due
from backend.app.workers.worker_status import write_heartbeat

logger = logging.getLogger(__name__)
repository = ReminderRepository()
RETRY_DELAYS = (30, 120, 600, 1800)
POLL_FAILURE_BASE_BACKOFF_SECONDS = 5
POLL_FAILURE_MAX_BACKOFF_SECONDS = 30
MAX_CONSECUTIVE_POLL_FAILURES = 5
PROJECT_ROOT = Path(__file__).resolve().parents[3]


class PollFailureThresholdExceeded(RuntimeError):
    """Raised by the standalone process so Compose can restart a failed worker."""


def private_key_path() -> Path | None:
    configured = os.getenv("PETCARE_VAPID_PRIVATE_KEY_FILE", "").strip()
    if not configured:
        return None
    path = Path(configured)
    return path if path.is_absolute() else PROJECT_ROOT / path


def vapid_configured() -> bool:
    return bool(
        os.getenv("PETCARE_VAPID_PUBLIC_KEY", "").strip()
        and private_key_path() is not None
        and private_key_path().is_file()
    )


def _send(subscription: dict, reminder: dict) -> None:
    from pywebpush import webpush

    due_at = datetime.fromisoformat(reminder["due_at"])
    local_due = due_at.astimezone(ZoneInfo(reminder.get("timezone", "UTC")))

    subject = os.getenv("PETCARE_VAPID_SUBJECT", "").strip()
    if not subject:
        subject = "mailto:local-dev@example.invalid"
    elif "@" in subject and not subject.lower().startswith("mailto:"):
        # Accept the common .env form of a bare contact email as well.
        subject = f"mailto:{subject}"

    webpush(
        subscription_info=json.loads(subscription["subscription_json"]),
        data=json.dumps(
            {
                "id": reminder["id"],
                "tag": f"{reminder['id']}.{reminder['due_at']}",
                "title": f"{reminder['pet_name']}：{reminder['title']}",
                "body": f"提醒时间：{local_due:%Y-%m-%d %H:%M} ({reminder.get('timezone', 'UTC')})",
                "url": "/app/",
            },
            ensure_ascii=False,
        ),
        vapid_private_key=str(private_key_path()),
        vapid_claims={"sub": subject},
        ttl=60 * 60 * 24,
    )


async def _deliver(reminder: dict) -> dict[str, object]:
    occurrence_due_at = reminder["due_at"]
    attempt = int(reminder["delivery_attempts"])
    subscriptions = repository.push_subscriptions(household_id=reminder["household_id"])
    if not subscriptions:
        error = "No active browser push subscription for this household"
        next_attempt_at = datetime.now(timezone.utc) + timedelta(minutes=10)
        repository.mark_delivery(
            reminder["id"],
            delivered=False,
            error=error,
            next_attempt_at=next_attempt_at,
            occurrence_due_at=occurrence_due_at,
            attempt=attempt,
            detail=safe_delivery_error(error),
        )
        outcome = {
            "result": "no_subscription",
            "successful_subscriptions": 0,
            "failed_subscriptions": 1,
            "retry_scheduled": True,
        }
        log_event(
            logger,
            "reminder_delivery_attempt",
            reminder_id=reminder["id"],
            attempt=attempt,
            **outcome,
            next_attempt_at=next_attempt_at.isoformat(),
        )
        return outcome

    successful = 0
    failures: list[str] = []
    for subscription in subscriptions:
        try:
            await asyncio.to_thread(_send, subscription, reminder)
            successful += 1
        except Exception as exc:  # provider/network errors are retried by the worker
            status_code = getattr(getattr(exc, "response", None), "status_code", None)
            error_type = type(exc).__name__
            failures.append(error_type)
            log_event(
                logger,
                "reminder_push_failed",
                level=logging.WARNING,
                reminder_id=reminder["id"],
                attempt=attempt,
                error_type=error_type,
                status_code=status_code,
            )
            if status_code in (404, 410):
                repository.deactivate_push_subscription(
                    subscription["endpoint"], error=f"{error_type}: {status_code}"
                )

    if successful:
        detail = f"推送服务已接受 {successful} 个浏览器订阅。"
        if failures:
            detail += f"另有 {len(failures)} 个订阅失败：{safe_delivery_error('; '.join(failures))}"
        if reminder["recurrence"] in {"daily", "weekly"}:
            next_due_at = next_recurring_due(
                due_at=reminder["due_at"],
                recurrence=reminder["recurrence"],
                timezone_name=reminder["timezone"],
            )
            repository.advance_recurring_delivery(
                reminder["id"],
                next_due_at=next_due_at,
                occurrence_due_at=occurrence_due_at,
                attempt=attempt,
                detail=detail,
            )
        else:
            repository.mark_delivery(
                reminder["id"],
                delivered=True,
                occurrence_due_at=occurrence_due_at,
                attempt=attempt,
                detail=detail,
            )
        outcome = {
            "result": "partial" if failures else "delivered",
            "successful_subscriptions": successful,
            "failed_subscriptions": len(failures),
            "retry_scheduled": False,
        }
        log_event(
            logger,
            "reminder_delivery_attempt",
            reminder_id=reminder["id"],
            attempt=attempt,
            **outcome,
        )
        return outcome

    delay = (
        RETRY_DELAYS[min(attempt - 1, len(RETRY_DELAYS) - 1)]
        if attempt <= len(RETRY_DELAYS)
        else None
    )
    next_attempt = (
        datetime.now(timezone.utc) + timedelta(seconds=delay) if delay else None
    )
    error = "; ".join(failures) or "Web Push delivery failed"
    repository.mark_delivery(
        reminder["id"],
        delivered=False,
        error=error,
        next_attempt_at=next_attempt,
        occurrence_due_at=occurrence_due_at,
        attempt=attempt,
        detail=safe_delivery_error(error),
    )
    outcome = {
        "result": "failed",
        "successful_subscriptions": 0,
        "failed_subscriptions": len(failures) or 1,
        "retry_scheduled": delay is not None,
    }
    log_event(
        logger,
        "reminder_delivery_attempt",
        level=logging.WARNING,
        reminder_id=reminder["id"],
        attempt=attempt,
        **outcome,
        next_attempt_at=next_attempt.isoformat() if next_attempt else None,
    )
    return outcome


def poll_failure_backoff_seconds(failure_count: int) -> int:
    if failure_count < 1:
        return 0
    return min(
        POLL_FAILURE_BASE_BACKOFF_SECONDS * 2 ** (failure_count - 1),
        POLL_FAILURE_MAX_BACKOFF_SECONDS,
    )


def initialize_worker_database() -> None:
    """Initialize SQLite locally; PostgreSQL schema and households have owners."""
    if repository_engine().dialect.name == "sqlite":
        initialize_database()


async def run_reminder_worker(
    *, poll_seconds: int = 5, exit_on_failure_threshold: bool = False
) -> None:
    state: dict[str, object] = {
        "worker": "reminder",
        "status": "starting",
        "vapid_configured": vapid_configured(),
        "poll_count": 0,
        "last_claimed_count": 0,
        "claimed_total": 0,
        "delivery_success_total": 0,
        "delivery_failure_total": 0,
        "retry_scheduled_total": 0,
        "last_poll_at": None,
        "last_successful_poll_at": None,
        "last_error_at": None,
        "last_error_type": None,
        "last_delivery_at": None,
        "last_delivery_result": None,
        "last_retry_scheduled": None,
        "consecutive_poll_failures": 0,
        "poll_backoff_seconds": 0,
    }
    write_heartbeat(state)
    log_event(
        logger,
        "reminder_worker_started",
        poll_seconds=poll_seconds,
        vapid_configured=bool(state["vapid_configured"]),
    )
    consecutive_poll_failures = 0
    while True:
        cycle_started = monotonic()
        cycle_at = datetime.now(timezone.utc)
        claimed_count = 0
        configured = vapid_configured()
        state["vapid_configured"] = configured
        try:
            if configured:
                due = await asyncio.to_thread(repository.claim_due, now=cycle_at)
                claimed_count = len(due)
                for reminder in due:
                    outcome = await _deliver(reminder)
                    state["delivery_success_total"] = int(
                        state["delivery_success_total"]
                    ) + int(outcome["successful_subscriptions"])
                    state["delivery_failure_total"] = int(
                        state["delivery_failure_total"]
                    ) + int(outcome["failed_subscriptions"])
                    state["retry_scheduled_total"] = int(
                        state["retry_scheduled_total"]
                    ) + int(bool(outcome["retry_scheduled"]))
                    state["last_delivery_at"] = datetime.now(timezone.utc).isoformat()
                    state["last_delivery_result"] = outcome["result"]
                    state["last_retry_scheduled"] = outcome["retry_scheduled"]
                state["status"] = "ok"
                state["last_successful_poll_at"] = datetime.now(
                    timezone.utc
                ).isoformat()
            else:
                state["status"] = "idle"
            state["last_error_type"] = None
            consecutive_poll_failures = 0
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            consecutive_poll_failures += 1
            state["status"] = "error"
            state["last_error_at"] = datetime.now(timezone.utc).isoformat()
            state["last_error_type"] = type(exc).__name__
            backoff_seconds = poll_failure_backoff_seconds(consecutive_poll_failures)
            log_event(
                logger,
                "reminder_worker_poll_failed",
                level=logging.ERROR,
                error_type=type(exc).__name__,
                consecutive_failures=consecutive_poll_failures,
                backoff_seconds=backoff_seconds,
            )
        else:
            backoff_seconds = 0

        state["poll_count"] = int(state["poll_count"]) + 1
        state["last_poll_at"] = datetime.now(timezone.utc).isoformat()
        state["last_claimed_count"] = claimed_count
        state["claimed_total"] = int(state["claimed_total"]) + claimed_count
        state["consecutive_poll_failures"] = consecutive_poll_failures
        state["poll_backoff_seconds"] = backoff_seconds
        write_heartbeat(state)
        log_event(
            logger,
            "reminder_worker_poll",
            status=state["status"],
            poll_count=state["poll_count"],
            claimed_count=claimed_count,
            claimed_total=state["claimed_total"],
            duration_ms=round((monotonic() - cycle_started) * 1000, 2),
            delivery_success_total=state["delivery_success_total"],
            delivery_failure_total=state["delivery_failure_total"],
            retry_scheduled_total=state["retry_scheduled_total"],
            vapid_configured=configured,
            consecutive_poll_failures=consecutive_poll_failures,
            backoff_seconds=backoff_seconds,
        )
        if (
            exit_on_failure_threshold
            and consecutive_poll_failures >= MAX_CONSECUTIVE_POLL_FAILURES
        ):
            log_event(
                logger,
                "reminder_worker_stopping",
                level=logging.ERROR,
                reason="consecutive_poll_failure_threshold",
                consecutive_failures=consecutive_poll_failures,
            )
            raise PollFailureThresholdExceeded from None

        await asyncio.sleep(backoff_seconds or poll_seconds)


def main() -> None:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    initialize_worker_database()
    logger.info("Starting standalone reminder worker")
    try:
        asyncio.run(run_reminder_worker(exit_on_failure_threshold=True))
    except PollFailureThresholdExceeded:
        raise SystemExit(1) from None
    except KeyboardInterrupt:
        logger.info("Standalone reminder worker stopped")


if __name__ == "__main__":
    main()
