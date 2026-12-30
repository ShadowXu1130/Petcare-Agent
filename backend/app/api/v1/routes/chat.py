from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from backend.app.agent.care_action_graph import (
    CareActionApprovalGraph,
    care_action_result,
)
from backend.app.agent.checkpoint import SQLAlchemyCheckpointSaver
from backend.app.agent.nodes.event_extractor import create_event_extractor
from backend.app.core.security import get_household_id
from backend.app.db.repositories.conversation_repository import (
    ConversationHouseholdConflict,
)
from backend.app.services.chat_service import ChatService

router = APIRouter()
service = ChatService(extractor=create_event_extractor())


def care_graph(household_id: str) -> CareActionApprovalGraph:
    return CareActionApprovalGraph(
        household_id=household_id,
        checkpointer=SQLAlchemyCheckpointSaver(household_id=household_id),
        action_service=service,
        conversations=service.conversations,
    )


class ChatRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    message: str = Field(min_length=1, max_length=2000)
    conversation_id: UUID | None = None
    draft_only: bool = False


class ChatResponse(BaseModel):
    conversation_id: UUID
    status: str
    reply: str
    draft: dict
    care_event_id: str | None


@router.post("", response_model=ChatResponse)
def chat(
    payload: ChatRequest,
    household_id: str = Depends(get_household_id),
) -> ChatResponse:
    conversation_id = str(payload.conversation_id or uuid4())
    try:
        state = service.conversations.get(conversation_id, household_id=household_id)
        if (
            state
            and state["status"] in {"awaiting_confirmation", "duplicate_warning"}
            and not payload.draft_only
            and state["draft"].get("kind")
            not in {"calendar_appointment", "visit_summary_email"}
        ):
            action = None
            if service._is_cancellation(payload.message):
                action = "rejected"
            elif state[
                "status"
            ] == "awaiting_confirmation" and service._is_confirmation(payload.message):
                action = "approved"
            elif state[
                "status"
            ] == "duplicate_warning" and service._is_duplicate_override(
                payload.message
            ):
                action = "approved"
            if action:
                graph = care_graph(household_id)
                graph.ensure_pending(
                    conversation_id=conversation_id,
                    result=care_action_result(conversation_id, state),
                )
                result = graph.resume(conversation_id=conversation_id, action=action)
                return ChatResponse(**result)
        result = service.handle(
            payload.message,
            conversation_id,
            household_id=household_id,
            allow_resolution=not payload.draft_only,
        )
        if result["status"] in {"awaiting_confirmation", "duplicate_warning"}:
            care_graph(household_id).ensure_pending(
                conversation_id=conversation_id,
                result=result,
            )
    except ConversationHouseholdConflict as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found.",
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    return ChatResponse(**result)
