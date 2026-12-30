"""Lease and deliver checkpointed read-only tasks without storing credentials."""

import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import delete, insert, or_, select, update

from backend.app.agent.checkpoint import SQLAlchemyCheckpointSaver
from backend.app.db.database import repository_connect, repository_transaction
from backend.app.db.models.supporting import AgentReadTask

MAX_ATTEMPTS = 4
TASK_TTL = timedelta(hours=1)
_TABLE = AgentReadTask.__table__


def create_read_task(household_id: str, specialist: str, message: str) -> str:
    task_id = uuid4().hex
    with repository_connect() as connection:
        connection.execute(
            insert(_TABLE).values(
                household_id=household_id,
                id=task_id,
                specialist=specialist,
                message=message,
                expires_at=datetime.now(timezone.utc) + TASK_TTL,
                attempts=0,
            )
        )
    return task_id


def get_read_task(household_id: str, task_id: str) -> dict | None:
    with repository_connect() as connection:
        row = (
            connection.execute(
                select(_TABLE).where(
                    _TABLE.c.household_id == household_id,
                    _TABLE.c.id == task_id,
                    _TABLE.c.expires_at > datetime.now(timezone.utc),
                )
            )
            .mappings()
            .one_or_none()
        )
        return dict(row) if row else None


def claim_read_task(
    household_id: str,
    task_id: str,
    lease_seconds: float,
    *,
    approving_key_id: str,
    prior_lease_id: str | None = None,
) -> str | None:
    now = datetime.now(timezone.utc)
    lease_id = uuid4().hex
    expected = []
    if prior_lease_id is not None:
        expected = [
            _TABLE.c.lease_id == prior_lease_id,
            _TABLE.c.approving_key_id == approving_key_id,
        ]
    with repository_connect() as connection:
        changed = connection.execute(
            update(_TABLE)
            .where(
                _TABLE.c.household_id == household_id,
                _TABLE.c.id == task_id,
                _TABLE.c.expires_at > now,
                _TABLE.c.attempts < MAX_ATTEMPTS,
                _TABLE.c.result_json.is_(None),
                _TABLE.c.stop_reason.is_(None),
                or_(_TABLE.c.lease_until.is_(None), _TABLE.c.lease_until <= now),
                *expected,
            )
            .values(
                lease_id=lease_id,
                approving_key_id=approving_key_id,
                lease_until=now + timedelta(seconds=lease_seconds),
                attempts=_TABLE.c.attempts + 1,
            )
        )
        return lease_id if changed.rowcount else None


def interrupted_read_tasks(limit: int = 10) -> list[dict]:
    now = datetime.now(timezone.utc)
    with repository_connect() as connection:
        rows = (
            connection.execute(
                select(
                    _TABLE.c.household_id,
                    _TABLE.c.id,
                    _TABLE.c.lease_id,
                    _TABLE.c.approving_key_id,
                )
                .where(
                    _TABLE.c.lease_until <= now,
                    _TABLE.c.expires_at > now,
                    _TABLE.c.attempts < MAX_ATTEMPTS,
                    _TABLE.c.result_json.is_(None),
                    _TABLE.c.stop_reason.is_(None),
                )
                .order_by(_TABLE.c.lease_until)
                .limit(limit)
            )
            .mappings()
            .all()
        )
        return [dict(row) for row in rows]


def settle_read_task(
    household_id: str,
    task_id: str,
    lease_id: str,
    *,
    result: dict | None = None,
    stop_reason: str | None = None,
) -> bool:
    with repository_connect() as connection:
        changed = connection.execute(
            update(_TABLE)
            .where(
                _TABLE.c.household_id == household_id,
                _TABLE.c.id == task_id,
                _TABLE.c.lease_id == lease_id,
            )
            .values(
                lease_id=None,
                lease_until=None,
                stop_reason=stop_reason,
                result_json=json.dumps(result, ensure_ascii=False)
                if result is not None
                else None,
            )
        )
        return bool(changed.rowcount)


def purge_read_tasks() -> None:
    now = datetime.now(timezone.utc)
    with repository_transaction():
        with repository_connect() as connection:
            expired = connection.execute(
                delete(_TABLE)
                .where(
                    _TABLE.c.expires_at <= now,
                    or_(_TABLE.c.lease_until.is_(None), _TABLE.c.lease_until <= now),
                )
                .returning(_TABLE.c.household_id, _TABLE.c.specialist, _TABLE.c.id)
            ).all()
        for household_id, specialist, task_id in expired:
            SQLAlchemyCheckpointSaver(household_id=household_id).delete_thread(
                f"read-task:{specialist}:{task_id}"
            )
