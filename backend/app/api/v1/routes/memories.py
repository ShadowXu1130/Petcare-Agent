from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from backend.app.core.security import get_household_id
from backend.app.db.repositories.conversation_repository import ConversationRepository
from backend.app.db.repositories.memory_repository import (
    MemoryConflict,
    MemoryPrivacyError,
)
from backend.app.services.memory_service import MemoryService
from backend.app.services.memory_privacy import (
    forget_filter,
    memory_settings,
    save_memory_settings,
)
from backend.app.services.memory_suggestions import (
    extract_memory_suggestion,
    list_suggestions,
    resolve_suggestion,
)


router = APIRouter()
service = MemoryService()


class MemoryWrite(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    namespace: str = Field(default="profile", pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    key: str = Field(min_length=1, max_length=128, pattern=r"^[^\r\n]+$")
    content: str = Field(min_length=1, max_length=2000)
    tags: list[str] = Field(default_factory=list, max_length=20)
    expected_version: int | None = Field(default=None, ge=1)
    expected_id: UUID | None = None
    retention_days: int | None = Field(default=None, ge=1, le=3650)
    expires_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def validate_expiration(self):
        if self.retention_days is not None and self.expires_at is not None:
            raise ValueError("Use retention_days or expires_at")
        if self.expires_at is not None and self.expires_at <= datetime.now(
            timezone.utc
        ):
            raise ValueError("expires_at must be in the future")
        return self


@router.post("", status_code=status.HTTP_201_CREATED)
def remember(
    payload: MemoryWrite, household_id: str = Depends(get_household_id)
) -> dict:
    tags = [tag.strip()[:64] for tag in payload.tags if tag.strip()]
    try:
        return service.remember(
            household_id=household_id,
            namespace=payload.namespace,
            memory_key=payload.key,
            content=payload.content,
            tags=tags,
            expected_version=payload.expected_version,
            expected_id=str(payload.expected_id) if payload.expected_id else None,
            expires_at=datetime.now(timezone.utc)
            + timedelta(days=payload.retention_days)
            if payload.retention_days is not None
            else (
                payload.expires_at.astimezone(timezone.utc)
                if payload.expires_at
                else None
            ),
        )
    except MemoryPrivacyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except MemoryConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("")
def search_memories(
    q: str = Query(default="", max_length=500),
    namespace: str | None = Query(default=None, pattern=r"^[a-z][a-z0-9_-]{0,63}$"),
    limit: int = Query(default=5, ge=1, le=20),
    household_id: str = Depends(get_household_id),
) -> list[dict]:
    return service.search(
        household_id=household_id,
        query=q,
        namespace=namespace,
        limit=limit,
    )


class HouseholdMemorySettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recall_enabled: bool
    suggestions_enabled: bool


@router.get("/settings", response_model=HouseholdMemorySettings)
def get_memory_settings(household_id: str = Depends(get_household_id)) -> dict:
    return memory_settings(household_id)


@router.put("/settings", response_model=HouseholdMemorySettings)
def update_memory_settings(
    payload: HouseholdMemorySettings, household_id: str = Depends(get_household_id)
) -> dict:
    return save_memory_settings(household_id, payload.model_dump())


@router.get("/manage")
def manage_memories(household_id: str = Depends(get_household_id)) -> list[dict]:
    return service.repository.candidates(
        household_id=household_id, include_inactive=True, limit=50
    )


@router.get("/by-id/{memory_id}/versions")
def memory_versions(
    memory_id: UUID, household_id: str = Depends(get_household_id)
) -> list[dict]:
    versions = service.repository.revisions(
        household_id=household_id, memory_id=str(memory_id)
    )
    if versions is None:
        raise HTTPException(status_code=404, detail="Memory not found")
    return versions


class RestoreMemoryRevision(BaseModel):
    revision: int = Field(ge=1)
    expected_version: int = Field(ge=1)


@router.post("/by-id/{memory_id}/restore")
def restore_memory_revision(
    memory_id: UUID,
    payload: RestoreMemoryRevision,
    household_id: str = Depends(get_household_id),
) -> dict:
    try:
        row = service.repository.restore_revision(
            household_id=household_id,
            memory_id=str(memory_id),
            revision=payload.revision,
            expected_version=payload.expected_version,
        )
    except MemoryPrivacyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except MemoryConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if row is None:
        raise HTTPException(status_code=404, detail="找不到可恢复的历史版本。")
    return row


class MemoryCandidateRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


@router.post("/candidate")
def suggest_memory(
    payload: MemoryCandidateRequest, household_id: str = Depends(get_household_id)
) -> dict:
    forgotten = forget_filter(household_id, include_expired=True)
    candidate = (
        extract_memory_suggestion(payload.message)
        if not forgotten.matches(payload.message)
        else None
    )
    return {
        "candidate": {
            key: candidate[key] for key in ("namespace", "key", "content", "tags")
        }
        if candidate
        else None
    }


class MemorySuggestionDecision(BaseModel):
    approve: bool
    expected_version: int | None = Field(default=None, ge=1)


@router.get("/suggestions")
def pending_suggestions(household_id: str = Depends(get_household_id)) -> list[dict]:
    return list_suggestions(household_id)


@router.post("/suggestions/{turn_id}")
def decide_suggestion(
    turn_id: str,
    payload: MemorySuggestionDecision,
    household_id: str = Depends(get_household_id),
) -> dict:
    try:
        value = resolve_suggestion(
            household_id=household_id,
            turn_id=turn_id,
            approve=payload.approve,
            expected_version=payload.expected_version,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="找不到待确认的记忆候选。") from exc
    except MemoryPrivacyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except MemoryConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"memory": value}


@router.post("/episodes/{turn_id}", status_code=status.HTTP_201_CREATED)
def remember_episode(
    turn_id: str, household_id: str = Depends(get_household_id)
) -> dict:
    row = ConversationRepository().get(turn_id, household_id=household_id)
    if not row or not row["draft"].get("agent_answer"):
        raise HTTPException(status_code=404, detail="Conversation turn not found")
    try:
        return service.remember(
            household_id=household_id,
            namespace="episode",
            memory_key=turn_id,
            content=row["original_message"][:2000],
            tags=["conversation"],
            source="user_saved_turn",
        )
    except MemoryPrivacyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except MemoryConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.delete("/by-id/{memory_id}", status_code=status.HTTP_204_NO_CONTENT)
def forget_by_id(
    memory_id: UUID,
    household_id: str = Depends(get_household_id),
    expected_version: int | None = Query(default=None, ge=1),
) -> None:
    try:
        removed = service.forget_by_id(
            household_id=household_id,
            memory_id=str(memory_id),
            expected_version=expected_version,
        )
    except MemoryPrivacyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except MemoryConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not removed:
        raise HTTPException(status_code=404, detail="Memory not found")


@router.delete("/{namespace}/{memory_key:path}", status_code=status.HTTP_204_NO_CONTENT)
def forget(
    namespace: str,
    memory_key: str,
    household_id: str = Depends(get_household_id),
) -> None:
    if not service.forget(
        household_id=household_id, namespace=namespace, memory_key=memory_key
    ):
        raise HTTPException(status_code=404, detail="Memory not found")
