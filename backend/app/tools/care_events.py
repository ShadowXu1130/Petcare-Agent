from typing import Any

from pydantic import Field

from backend.app.schemas.care_event import (
    CareEventCreate,
    CareEventHistoryQuery,
    CareEventVisitSummaryQuery,
)
from backend.app.services.care_event_service import CareEventService


class CreateCareEventTool:
    name = "create_care_event"
    description = "Persist a user-confirmed pet-care event."
    input_model = CareEventCreate

    def __init__(self, service: CareEventService | None = None) -> None:
        self.service = service or CareEventService()

    def execute(
        self,
        payload: CareEventCreate,
        *,
        household_id: str,
        idempotency_key: str | None,
    ) -> dict[str, Any]:
        if idempotency_key is None:
            raise ValueError("Creating a care event requires an idempotency key.")
        record, created = self.service.create(
            payload,
            household_id=household_id,
            idempotency_key=idempotency_key,
        )
        return {"care_event_id": record["id"], "created": created}

    @staticmethod
    def audit_output(output: dict[str, Any]) -> dict[str, Any]:
        return output


class ListCareEventsInput(CareEventHistoryQuery):
    search_text: str | None = Field(default=None, min_length=1, max_length=200)
    include_total: bool = False


class ListCareEventsTool:
    name = "list_care_events"
    description = "Read care history in the current household, with optional type, keyword, and time filters. Set include_total for an exact count across all matching pages."
    input_model = ListCareEventsInput

    def __init__(self, service: CareEventService | None = None) -> None:
        self.service = service or CareEventService()

    def execute(
        self,
        payload: ListCareEventsInput,
        *,
        household_id: str,
        idempotency_key: str | None,
    ) -> dict[str, Any]:
        filters = {
            "household_id": household_id,
            "pet_name": payload.pet_name,
            "event_type": payload.event_type.value if payload.event_type else None,
            "search_text": payload.search_text,
            "occurred_after": payload.occurred_after,
            "occurred_before": payload.occurred_before,
        }
        records = self.service.list(
            **filters, limit=payload.limit, offset=payload.offset
        )
        public_fields = (
            "id",
            "pet_name",
            "event_type",
            "occurred_at",
            "description",
            "quantity",
        )
        result = {
            "events": [
                {field: record[field] for field in public_fields} for record in records
            ]
        }
        if payload.include_total or any(
            (
                payload.event_type,
                payload.search_text,
                payload.occurred_after,
                payload.occurred_before,
            )
        ):
            result["total_events"] = self.service.count_history(**filters)
            result["has_more"] = payload.offset + len(records) < result["total_events"]
        return result

    @staticmethod
    def audit_output(output: dict[str, Any]) -> dict[str, Any]:
        events = output.get("events", [])
        return {
            "event_count": len(events),
            "event_ids": [event["id"] for event in events],
        }


class SummarizeCareEventsTool:
    name = "summarize_care_events"
    description = (
        "Read a registered pet's saved care events in a timezone-aware date range "
        "and return chronological records, counts by event type, explicit unit-safe "
        "feeding totals, and weight measurements/trend. The event "
        "timeline is limited to the requested limit (default 50, maximum 100); "
        "the result marks when the timeline is truncated."
    )
    input_model = CareEventVisitSummaryQuery

    def __init__(self, service: CareEventService | None = None) -> None:
        self.service = service or CareEventService()

    def execute(
        self,
        payload: CareEventVisitSummaryQuery,
        *,
        household_id: str,
        idempotency_key: str | None,
    ) -> dict[str, Any]:
        return self.service.visit_summary(
            household_id=household_id,
            pet_name=payload.pet_name,
            start=payload.start,
            end=payload.end,
            event_limit=payload.limit,
        )

    @staticmethod
    def audit_output(output: dict[str, Any]) -> dict[str, Any]:
        events = output.get("events", [])
        return {
            "total_events": output.get("total_events", 0),
            "counts_by_type": output.get("counts_by_type", {}),
            "feeding_quantity_totals": output.get("feeding_quantity_totals", {}),
            "weight_measurement_count": len(
                (output.get("weight_summary") or {}).get("measurements", [])
            ),
            "event_ids": [event["id"] for event in events],
            "truncated": output.get("truncated", False),
        }
