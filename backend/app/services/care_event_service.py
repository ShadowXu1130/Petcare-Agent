from __future__ import annotations

import re
from math import isfinite
from datetime import datetime
from typing import Any

from backend.app.db.repositories.care_event_repository import CareEventRepository
from backend.app.schemas.care_event import CareEventCreate, CareEventUpdate
from backend.app.services.pet_service import PetService


class IdempotencyConflict(Exception):
    """Raised when a key is reused for a different care event."""


class CareEventService:
    _NUMBER_WORDS = {"半": 0.5, "一": 1.0, "两": 2.0, "二": 2.0}
    _AMOUNT = re.compile(
        r"(?<![\d.\-−])(?P<number>\d{1,8}(?:\.\d{1,6})?|半|一|两|二)\s*"
        r"(?P<unit>kg(?![a-z])|公斤|千克|g(?![a-z])|克|ml(?![a-z])|毫升|包|袋|罐)",
        re.I,
    )

    @classmethod
    def _amount_value(cls, raw: str) -> float:
        return cls._NUMBER_WORDS[raw] if raw in cls._NUMBER_WORDS else float(raw)

    def __init__(
        self,
        repository: CareEventRepository | None = None,
        pets: PetService | None = None,
    ) -> None:
        self.repository = repository or CareEventRepository()
        self.pets = pets or PetService()

    def create(
        self,
        payload: CareEventCreate,
        *,
        household_id: str,
        idempotency_key: str | None,
    ) -> tuple[dict[str, Any], bool]:
        if idempotency_key is not None:
            replay = self.replay_creation(
                payload, household_id=household_id, idempotency_key=idempotency_key
            )
            if replay is not None:
                return replay, False
        pet = self.pets.get_by_name(household_id=household_id, name=payload.pet_name)
        scoped_idempotency_key = (
            f"{household_id}:{idempotency_key}" if idempotency_key is not None else None
        )
        record, created = self.repository.create(
            household_id=household_id,
            pet_id=pet["id"],
            pet_name=pet["name"],
            event_type=payload.event_type.value,
            occurred_at=payload.occurred_at,
            description=payload.description,
            quantity=payload.quantity,
            idempotency_key=scoped_idempotency_key,
        )
        if not created and not self._same_payload(record, payload):
            raise IdempotencyConflict(
                "This Idempotency-Key was already used for a different care event."
            )
        return record, created

    def replay_creation(
        self, payload: CareEventCreate, *, household_id: str, idempotency_key: str
    ) -> dict | None:
        record = self.repository.get_by_key(
            household_id=household_id,
            idempotency_key=f"{household_id}:{idempotency_key}",
        )
        if record is not None and not self._same_payload(record, payload):
            raise IdempotencyConflict(
                "This Idempotency-Key was already used for a different care event."
            )
        return record

    def list(
        self,
        *,
        household_id: str,
        pet_name: str | None,
        event_type: str | None = None,
        search_text: str | None = None,
        sort_order: str = "newest",
        occurred_after: datetime | None = None,
        occurred_before: datetime | None = None,
        limit: int,
        offset: int = 0,
    ) -> list[dict]:
        return self.repository.list(
            household_id=household_id,
            pet_name=pet_name,
            event_type=event_type,
            search_text=search_text,
            sort_order=sort_order,
            occurred_after=occurred_after,
            occurred_before=occurred_before,
            limit=limit,
            offset=offset,
        )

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
        return self.repository.count_history(
            household_id=household_id,
            pet_name=pet_name,
            event_type=event_type,
            search_text=search_text,
            occurred_after=occurred_after,
            occurred_before=occurred_before,
        )

    def update(
        self,
        event_id: str,
        payload: CareEventUpdate,
        *,
        household_id: str,
    ) -> dict | None:
        pet = self.pets.get_by_name(household_id=household_id, name=payload.pet_name)
        return self.repository.update(
            event_id,
            household_id=household_id,
            pet_id=pet["id"],
            pet_name=pet["name"],
            event_type=payload.event_type.value,
            occurred_at=payload.occurred_at,
            description=payload.description,
            quantity=payload.quantity,
        )

    def visit_summary(
        self,
        *,
        household_id: str,
        pet_name: str,
        start: datetime,
        end: datetime,
        event_limit: int = 500,
    ) -> dict[str, Any]:
        pet = self.pets.get_by_name(household_id=household_id, name=pet_name)
        result = self.repository.visit_summary(
            household_id=household_id,
            pet_id=pet["id"],
            start=start,
            end=end,
            event_limit=event_limit,
        )
        facts = self._deterministic_summary_facts(result["events"])
        return {
            "pet_name": pet["name"],
            "start": start,
            "end": end,
            **result,
            **facts,
        }

    @classmethod
    def _deterministic_summary_facts(cls, events: list[dict]) -> dict[str, Any]:
        """Compute only explicit, unit-safe facts; never infer missing quantities."""
        feeding_totals: dict[str, float] = {}
        feeding_evidence: dict[str, list[str]] = {}
        weights: list[dict[str, Any]] = []
        unit_names = {
            "kg": "kg",
            "公斤": "kg",
            "千克": "kg",
            "g": "g",
            "克": "g",
            "ml": "ml",
            "毫升": "ml",
            "包": "pouch",
            "袋": "pouch",
            "罐": "can",
        }
        for event in events:
            text = event.get("quantity") or event.get("description") or ""
            if re.search(
                r"约|大概|不详|未喂|没吃|剩余|计划|左右|[~～至到−]|\d\s*-\s*\d", text
            ):
                continue
            matches = list(cls._AMOUNT.finditer(text))
            if len(matches) != 1:
                continue
            match = matches[0]
            value = cls._amount_value(match.group("number"))
            if not isfinite(value) or value <= 0:
                continue
            unit = unit_names[match.group("unit").casefold()]
            if event.get("event_type") == "feeding":
                feeding_totals[unit] = feeding_totals.get(unit, 0.0) + value
                feeding_evidence.setdefault(unit, []).append(event["id"])
            elif event.get("event_type") == "weight" and unit in {"kg", "g"}:
                weights.append(
                    {
                        "event_id": event["id"],
                        "occurred_at": event["occurred_at"],
                        "kg": round(value / 1000 if unit == "g" else value, 3),
                    }
                )
        weight_summary = None
        if weights:
            first, last = weights[0]["kg"], weights[-1]["kg"]
            change = round(last - first, 3)
            weight_summary = {
                "first_kg": first,
                "last_kg": last,
                "change_kg": change,
                "min_kg": min(item["kg"] for item in weights),
                "max_kg": max(item["kg"] for item in weights),
                "trend": "up" if change > 0 else "down" if change < 0 else "stable",
                "measurements": weights,
            }
        return {
            "feeding_quantity_totals": {
                unit: round(value, 3) for unit, value in feeding_totals.items()
            },
            "feeding_quantity_evidence": feeding_evidence,
            "weight_summary": weight_summary,
        }

    @staticmethod
    def _same_payload(record: dict, payload) -> bool:
        stored_time = datetime.fromisoformat(record["occurred_at"])
        return (
            record["pet_name"].casefold() == payload.pet_name.casefold()
            and record["event_type"] == payload.event_type.value
            and stored_time == payload.occurred_at
            and record["description"] == payload.description
            and record["quantity"] == payload.quantity
        )
