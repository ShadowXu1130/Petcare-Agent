from datetime import datetime
from enum import Enum

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)


class CareEventType(str, Enum):
    feeding = "feeding"
    medication = "medication"
    symptom = "symptom"
    weight = "weight"
    appointment = "appointment"
    other = "other"


class CareEventSortOrder(str, Enum):
    newest = "newest"
    oldest = "oldest"


class CareEventCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    pet_name: str = Field(min_length=1, max_length=100, examples=["DouDou"])
    event_type: CareEventType
    occurred_at: datetime = Field(examples=["2026-12-07T17:00:00+08:00"])
    description: str = Field(min_length=1, max_length=2000)
    quantity: str | None = Field(default=None, max_length=200)

    @field_validator("occurred_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must include a timezone offset")
        return value


class CareEventUpdate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    pet_name: str = Field(min_length=1, max_length=100)
    event_type: CareEventType
    occurred_at: AwareDatetime
    description: str = Field(min_length=1, max_length=2000)
    quantity: str | None = Field(default=None, max_length=200)


class CareEventRead(BaseModel):
    id: str
    pet_id: str
    pet_name: str
    event_type: CareEventType
    occurred_at: datetime
    description: str
    quantity: str | None
    created_at: datetime


class CareEventHistoryQuery(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    pet_name: str | None = Field(default=None, min_length=1, max_length=100)
    event_type: CareEventType | None = None
    occurred_after: datetime | None = None
    occurred_before: datetime | None = None
    limit: int = Field(default=5, ge=1, le=20)
    offset: int = Field(default=0, ge=0)

    @field_validator("occurred_after", "occurred_before")
    @classmethod
    def require_timezone_for_filters(cls, value: datetime | None) -> datetime | None:
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("date filters must include a timezone offset")
        return value

    @model_validator(mode="after")
    def validate_date_range(self):
        if (
            self.occurred_after is not None
            and self.occurred_before is not None
            and self.occurred_after > self.occurred_before
        ):
            raise ValueError("occurred_after must be earlier than occurred_before")
        return self


class CareEventVisitSummary(BaseModel):
    pet_name: str
    start: datetime
    end: datetime
    total_events: int
    counts_by_type: dict[str, int]
    events: list[CareEventRead]
    truncated: bool
    feeding_quantity_totals: dict[str, float] = Field(default_factory=dict)
    feeding_quantity_evidence: dict[str, list[str]] = Field(default_factory=dict)
    weight_summary: dict | None = None
    manifest_sha256: str


class CareEventVisitSummaryQuery(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    pet_name: str = Field(min_length=1, max_length=100)
    start: AwareDatetime
    end: AwareDatetime
    limit: int = Field(default=50, ge=1, le=100)

    @model_validator(mode="after")
    def validate_date_range(self):
        if self.start > self.end:
            raise ValueError("start must be earlier than end")
        return self
