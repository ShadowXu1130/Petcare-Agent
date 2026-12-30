from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from pydantic import AwareDatetime

from backend.app.core.security import get_household_id
from backend.app.schemas.care_event import (
    CareEventCreate,
    CareEventRead,
    CareEventSortOrder,
    CareEventType,
    CareEventUpdate,
    CareEventVisitSummary,
)
from backend.app.services.care_event_service import (
    CareEventService,
    IdempotencyConflict,
)
from backend.app.services.pet_service import PetNotFound
from backend.app.services.summary_email import summary_manifest

router = APIRouter()
service = CareEventService()


@router.post("", response_model=CareEventRead)
def create_care_event(
    payload: CareEventCreate,
    response: Response,
    household_id: str = Depends(get_household_id),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        min_length=1,
        max_length=120,
        pattern=r"^[!-~]+$",
    ),
) -> CareEventRead:
    """Save a structured care event; repeated keyed requests do not create duplicates."""
    try:
        record, created = service.create(
            payload,
            household_id=household_id,
            idempotency_key=idempotency_key,
        )
    except IdempotencyConflict as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    except PetNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Pet '{exc}' is not registered. Create the pet profile first.",
        ) from exc

    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return CareEventRead(**record)


@router.get("", response_model=list[CareEventRead])
def list_care_events(
    pet_name: str | None = Query(default=None, min_length=1, max_length=100),
    event_type: CareEventType | None = Query(default=None),
    q: str | None = Query(default=None, min_length=1, max_length=200),
    sort: CareEventSortOrder = Query(default=CareEventSortOrder.newest),
    occurred_after: AwareDatetime | None = Query(default=None),
    occurred_before: AwareDatetime | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    household_id: str = Depends(get_household_id),
) -> list[CareEventRead]:
    if occurred_after and occurred_before and occurred_after > occurred_before:
        raise HTTPException(
            status_code=422,
            detail="occurred_after must be earlier than occurred_before",
        )
    records = service.list(
        household_id=household_id,
        pet_name=pet_name,
        event_type=event_type.value if event_type else None,
        search_text=q.strip() if q and q.strip() else None,
        sort_order=sort.value,
        occurred_after=occurred_after,
        occurred_before=occurred_before,
        limit=limit,
        offset=offset,
    )
    return [CareEventRead(**record) for record in records]


@router.patch("/{event_id}", response_model=CareEventRead)
def update_care_event(
    event_id: UUID,
    payload: CareEventUpdate,
    household_id: str = Depends(get_household_id),
) -> CareEventRead:
    try:
        record = service.update(str(event_id), payload, household_id=household_id)
    except PetNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Pet '{exc}' is not registered in this household.",
        ) from exc
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Care event not found in the current household.",
        )
    return CareEventRead(**record)


@router.get("/visit-summary", response_model=CareEventVisitSummary)
def get_visit_summary(
    pet_name: str = Query(min_length=1, max_length=100),
    start: AwareDatetime = Query(),
    end: AwareDatetime = Query(),
    household_id: str = Depends(get_household_id),
) -> CareEventVisitSummary:
    if start > end:
        raise HTTPException(status_code=422, detail="start must be earlier than end")
    try:
        summary = service.visit_summary(
            household_id=household_id,
            pet_name=pet_name,
            start=start,
            end=end,
        )
    except PetNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Pet '{exc}' is not registered. Create the pet profile first.",
        ) from exc
    return CareEventVisitSummary(**summary, manifest_sha256=summary_manifest(summary))
