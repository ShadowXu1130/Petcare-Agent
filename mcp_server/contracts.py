"""Wire contracts for the MCP tools. Keep the existing response envelopes."""

from typing import Literal

from typing_extensions import NotRequired, TypedDict

from backend.app.schemas.care_event import CareEventType, CareEventVisitSummary
from backend.app.schemas.knowledge import KnowledgeSearchHit


class CareRecord(TypedDict):
    id: str
    pet_name: str
    event_type: CareEventType
    occurred_at: str
    description: str
    quantity: str | None


class CareRecordPage(TypedDict):
    events: list[CareRecord]
    total_events: int
    has_more: bool


class WeightMeasurement(TypedDict):
    event_id: str
    occurred_at: str
    kg: float


class WeightFacts(TypedDict):
    first_kg: float
    last_kg: float
    change_kg: float
    min_kg: float
    max_kg: float
    trend: Literal["up", "down", "stable"]
    measurements: list[WeightMeasurement]


class VisitSummary(CareEventVisitSummary):
    weight_summary: WeightFacts | None = None


class KnowledgeResults(TypedDict):
    results: list[KnowledgeSearchHit]


class KnowledgeSourceResults(KnowledgeResults):
    truncated: bool


class MapPlace(TypedDict):
    poi_id: str | None
    name: str
    address: str
    phone: str
    hours: str
    weekly_hours: dict[str, str]
    today_hours: str
    distance_m: str
    requested_day_reported_open: bool
    requested_day_status: Literal["yes", "no", "unknown"]
    service_evidence: str | None
    url: str
    field_sources: dict[str, str]


class MapResults(TypedDict):
    source: Literal["高德地图"]
    checked_at: str
    today_weekday: str
    day: str
    category: Literal["clinic", "pet_shop"]
    species: Literal["cat", "dog"] | None
    results: list[MapPlace]


class CareDraft(TypedDict):
    pet_name: str
    event_type: CareEventType
    occurred_at: str
    description: str
    quantity: str | None


class PreparedCareDraft(TypedDict):
    conversation_id: str
    status: Literal["awaiting_confirmation"]
    draft: CareDraft
    confirmation_summary: str
    saved: Literal[False]
    next_step: str


class CareDecision(TypedDict):
    conversation_id: str
    status: str
    care_event_id: NotRequired[str | None]
    saved: bool
    reply: str
