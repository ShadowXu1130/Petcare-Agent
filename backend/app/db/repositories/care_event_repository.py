import json
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from backend.app.db.database import repository_connect, repository_engine
from backend.app.db.models import CareEvent


class CareEventRepository:
    def create(
        self,
        *,
        household_id: str,
        pet_id: str,
        pet_name: str,
        event_type: str,
        occurred_at: datetime,
        description: str,
        quantity: str | None,
        idempotency_key: str | None,
    ) -> tuple[dict, bool]:
        record = {
            "id": str(uuid4()),
            "household_id": household_id,
            "pet_id": pet_id,
            "pet_name": pet_name,
            "event_type": event_type,
            "occurred_at": occurred_at,
            "description": description,
            "quantity": quantity,
            "idempotency_key": idempotency_key,
            "created_at": datetime.now(timezone.utc),
        }

        with repository_connect() as connection:
            if idempotency_key is None:
                connection.execute(CareEvent.__table__.insert().values(**record))
                return self._public_record(record), True

            record["creation_snapshot"] = self._creation_snapshot(record)
            insert_statement = (
                pg_insert(CareEvent)
                if connection.dialect.name == "postgresql"
                else sqlite_insert(CareEvent)
            )
            connection.execute(
                insert_statement.values(**record).on_conflict_do_nothing(
                    index_elements=[CareEvent.idempotency_key]
                )
            )
            row = (
                connection.execute(
                    select(CareEvent.__table__).where(
                        CareEvent.idempotency_key == idempotency_key,
                        CareEvent.household_id == household_id,
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise RuntimeError(
                    "Care event idempotency conflict occurred but no matching record was found."
                )
            result = dict(row)
            return self._original_record(result), result["id"] == record["id"]

    def get_by_key(self, *, household_id: str, idempotency_key: str) -> dict | None:
        with repository_connect() as connection:
            row = (
                connection.execute(
                    select(CareEvent.__table__).where(
                        CareEvent.household_id == household_id,
                        CareEvent.idempotency_key == idempotency_key,
                    )
                )
                .mappings()
                .one_or_none()
            )
        return self._original_record(dict(row)) if row else None

    @classmethod
    def _creation_snapshot(cls, row: dict) -> str:
        return json.dumps(cls._public_record(dict(row)), ensure_ascii=False)

    @classmethod
    def _original_record(cls, row: dict) -> dict:
        if snapshot := row.get("creation_snapshot"):
            return json.loads(snapshot)
        return cls._public_record(row)

    def list(
        self,
        *,
        household_id: str,
        pet_name: str | None,
        event_type: str | None,
        search_text: str | None = None,
        sort_order: str = "newest",
        occurred_after: datetime | None,
        occurred_before: datetime | None,
        limit: int,
        offset: int,
    ) -> list[dict]:
        sqlite_backend = repository_engine().dialect.name == "sqlite"
        conditions = self._history_filters(
            household_id=household_id,
            pet_name=pet_name,
            event_type=event_type,
            search_text=search_text,
            occurred_after=occurred_after,
            occurred_before=occurred_before,
            sqlite_backend=sqlite_backend,
        )

        occurred_order = (
            func.julianday(CareEvent.occurred_at)
            if sqlite_backend
            else CareEvent.occurred_at
        )
        direction = (
            occurred_order.asc() if sort_order == "oldest" else occurred_order.desc()
        )
        created_direction = (
            CareEvent.created_at.asc()
            if sort_order == "oldest"
            else CareEvent.created_at.desc()
        )
        statement = (
            select(CareEvent.__table__)
            .where(*conditions)
            .order_by(direction, created_direction, CareEvent.id)
            .limit(limit)
            .offset(offset)
        )
        with repository_connect() as connection:
            rows = connection.execute(statement).mappings().all()
        return [self._public_record(dict(row)) for row in rows]

    def count_history(
        self,
        *,
        household_id: str,
        pet_name: str | None,
        event_type: str | None,
        search_text: str | None,
        occurred_after: datetime | None,
        occurred_before: datetime | None,
    ) -> int:
        with repository_connect() as connection:
            conditions = self._history_filters(
                household_id=household_id,
                pet_name=pet_name,
                event_type=event_type,
                search_text=search_text,
                occurred_after=occurred_after,
                occurred_before=occurred_before,
                sqlite_backend=connection.dialect.name == "sqlite",
            )
            return connection.execute(
                select(func.count()).select_from(CareEvent).where(*conditions)
            ).scalar_one()

    @staticmethod
    def _history_filters(
        *,
        household_id: str,
        pet_name: str | None,
        event_type: str | None,
        search_text: str | None,
        occurred_after: datetime | None,
        occurred_before: datetime | None,
        sqlite_backend: bool,
    ):
        conditions = [CareEvent.household_id == household_id]
        if pet_name:
            conditions.append(func.lower(CareEvent.pet_name) == pet_name.lower())
        if event_type:
            conditions.append(CareEvent.event_type == event_type)
        if search_text:
            term = search_text.lower()
            conditions.append(
                func.lower(CareEvent.pet_name).contains(term)
                | func.lower(CareEvent.description).contains(term)
                | func.lower(func.coalesce(CareEvent.quantity, "")).contains(term)
            )
        if occurred_after:
            if sqlite_backend:
                conditions.append(
                    func.julianday(CareEvent.occurred_at)
                    >= func.julianday(_utc_datetime(occurred_after).isoformat())
                )
            else:
                conditions.append(
                    CareEvent.occurred_at >= _utc_datetime(occurred_after)
                )
        if occurred_before:
            if sqlite_backend:
                conditions.append(
                    func.julianday(CareEvent.occurred_at)
                    <= func.julianday(_utc_datetime(occurred_before).isoformat())
                )
            else:
                conditions.append(
                    CareEvent.occurred_at <= _utc_datetime(occurred_before)
                )

        return conditions

    def update(
        self,
        event_id: str,
        *,
        household_id: str,
        pet_id: str,
        pet_name: str,
        event_type: str,
        occurred_at: datetime,
        description: str,
        quantity: str | None,
    ) -> dict | None:
        with repository_connect() as connection:
            needs_snapshot = (
                CareEvent.id == event_id,
                CareEvent.household_id == household_id,
                CareEvent.idempotency_key.is_not(None),
                CareEvent.creation_snapshot.is_(None),
            )
            # The write locks a legacy row until its pre-edit snapshot is saved.
            legacy_row = (
                connection.execute(
                    update(CareEvent)
                    .where(*needs_snapshot)
                    .values(creation_snapshot=None)
                    .returning(*CareEvent.__table__.c)
                )
                .mappings()
                .one_or_none()
            )
            if legacy_row:
                connection.execute(
                    update(CareEvent)
                    .where(*needs_snapshot)
                    .values(creation_snapshot=self._creation_snapshot(dict(legacy_row)))
                )
            changed = connection.execute(
                update(CareEvent)
                .where(CareEvent.id == event_id, CareEvent.household_id == household_id)
                .values(
                    pet_id=pet_id,
                    pet_name=pet_name,
                    event_type=event_type,
                    occurred_at=occurred_at,
                    description=description,
                    quantity=quantity,
                )
            ).rowcount
            if not changed:
                return None
            row = (
                connection.execute(
                    select(CareEvent.__table__).where(
                        CareEvent.id == event_id, CareEvent.household_id == household_id
                    )
                )
                .mappings()
                .first()
            )
        return self._public_record(dict(row)) if row else None

    def visit_summary(
        self,
        *,
        household_id: str,
        pet_id: str,
        start: datetime,
        end: datetime,
        event_limit: int = 500,
    ) -> dict:
        sqlite_backend = repository_engine().dialect.name == "sqlite"
        start_filter = (
            func.julianday(CareEvent.occurred_at)
            >= func.julianday(_utc_datetime(start).isoformat())
            if sqlite_backend
            else CareEvent.occurred_at >= _utc_datetime(start)
        )
        end_filter = (
            func.julianday(CareEvent.occurred_at)
            <= func.julianday(_utc_datetime(end).isoformat())
            if sqlite_backend
            else CareEvent.occurred_at <= _utc_datetime(end)
        )
        filters = (
            CareEvent.household_id == household_id,
            CareEvent.pet_id == pet_id,
            start_filter,
            end_filter,
        )
        with repository_connect() as connection:
            total = connection.execute(
                select(func.count()).select_from(CareEvent).where(*filters)
            ).scalar_one()
            grouped = (
                connection.execute(
                    select(
                        CareEvent.event_type,
                        func.count().label("event_count"),
                    )
                    .where(*filters)
                    .group_by(CareEvent.event_type)
                    .order_by(CareEvent.event_type)
                )
                .mappings()
                .all()
            )
            occurred_order = (
                func.julianday(CareEvent.occurred_at)
                if sqlite_backend
                else CareEvent.occurred_at
            )
            rows = (
                connection.execute(
                    select(CareEvent.__table__)
                    .where(*filters)
                    .order_by(occurred_order.asc(), CareEvent.created_at.asc())
                    .limit(event_limit)
                )
                .mappings()
                .all()
            )
        return {
            "total_events": total,
            "counts_by_type": {
                row["event_type"]: row["event_count"] for row in grouped
            },
            "events": [self._public_record(dict(row)) for row in rows],
            "truncated": total > event_limit,
        }

    @staticmethod
    def _public_record(row: dict) -> dict:
        row.pop("idempotency_key", None)
        row.pop("creation_snapshot", None)
        for key in ("occurred_at", "created_at"):
            value = row.get(key)
            if isinstance(value, datetime):
                row[key] = value.isoformat()
        return row


def _utc_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
