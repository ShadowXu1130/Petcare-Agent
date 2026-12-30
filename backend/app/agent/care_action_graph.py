"""Durable approval graph for care-event writes."""

from typing import Any, Literal, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from backend.app.agent.checkpoint import mark_checkpoint_thread
from backend.app.db.repositories.conversation_repository import ConversationRepository
from backend.app.services.chat_service import ChatService
from backend.app.agent.workflow_policy import (
    APPROVAL_WORKFLOW_VERSION,
    new_approval_expiry,
    validate_resumable_workflow,
)


CareActionDecision = Literal["approved", "rejected"]


def care_action_result(
    conversation_id: str, state: dict, *, reply: str = ""
) -> dict[str, Any]:
    """Adapt a persisted care draft to the graph's public result shape."""
    return {
        "conversation_id": conversation_id,
        "status": state["status"],
        "reply": reply,
        "draft": state["draft"],
        "care_event_id": state.get("care_event_id"),
    }


class CareActionState(TypedDict, total=False):
    conversation_id: str
    message: str
    decision: CareActionDecision
    result: dict[str, Any]
    status: str
    care_event_id: str | None
    workflow_version: str
    approval_expires_at: str


class CareActionApprovalGraph:
    """Prepare, pause, execute, and verify one care-event action."""

    THREAD_PREFIX = "care-action:"
    PENDING_STATUSES = {"awaiting_confirmation", "duplicate_warning"}

    def __init__(
        self,
        *,
        household_id: str,
        checkpointer: BaseCheckpointSaver,
        action_service: ChatService | None = None,
        conversations: ConversationRepository | None = None,
    ) -> None:
        self.household_id = household_id
        self.checkpointer = checkpointer
        self.action_service = action_service or ChatService()
        self.conversations = conversations or ConversationRepository()

        builder = StateGraph(CareActionState)
        builder.add_node("prepare", self._prepare)
        builder.add_node("await_human", self._await_human)
        builder.add_node("execute", self._execute)
        builder.add_node("verify", self._verify)
        builder.add_edge(START, "prepare")
        builder.add_conditional_edges(
            "prepare", self._next_after_result, {"pause": "await_human", "end": END}
        )
        builder.add_edge("await_human", "execute")
        builder.add_edge("execute", "verify")
        builder.add_conditional_edges(
            "verify", self._next_after_result, {"pause": "await_human", "end": END}
        )
        self.graph = builder.compile(checkpointer=checkpointer)

    @classmethod
    def _config(cls, conversation_id: str) -> dict:
        return {
            "configurable": {
                "thread_id": f"{cls.THREAD_PREFIX}{conversation_id}",
            }
        }

    def _prepare(self, state: CareActionState) -> dict:
        if "result" in state:
            return {}
        result = self.action_service.handle(
            state["message"],
            state["conversation_id"],
            household_id=self.household_id,
        )
        return self._result_update(result)

    @staticmethod
    def _await_human(state: CareActionState) -> dict:
        result = state["result"]
        decision = interrupt(
            {
                "kind": "care_event_approval",
                "conversation_id": state["conversation_id"],
                "status": result["status"],
                "draft": result["draft"],
            }
        )
        action = decision.get("action") if isinstance(decision, dict) else None
        if action not in {"approved", "rejected"}:
            raise ValueError("Care action decision must be approved or rejected")
        return {"decision": action}

    def _execute(self, state: CareActionState) -> dict:
        if state["decision"] == "rejected":
            message = "取消"
        elif state["status"] == "duplicate_warning":
            message = "仍然保存"
        else:
            message = "确认保存"
        result = self.action_service.handle(
            message,
            state["conversation_id"],
            household_id=self.household_id,
        )
        return self._result_update(result)

    def _verify(self, state: CareActionState) -> dict:
        persisted = self.conversations.get(
            state["conversation_id"], household_id=self.household_id
        )
        if persisted is None:
            raise RuntimeError("Care action disappeared during execution")
        result = state["result"]
        if persisted["status"] != result["status"]:
            raise RuntimeError("Care action result does not match persisted state")
        if result["status"] == "completed" and persisted["care_event_id"] != result.get(
            "care_event_id"
        ):
            raise RuntimeError("Care action event id does not match persisted state")
        return {
            "status": persisted["status"],
            "care_event_id": persisted["care_event_id"],
        }

    @classmethod
    def _next_after_result(cls, state: CareActionState) -> Literal["pause", "end"]:
        return "pause" if state["status"] in cls.PENDING_STATUSES else "end"

    @staticmethod
    def _result_update(result: dict[str, Any]) -> dict[str, Any]:
        return {
            "result": result,
            "status": result["status"],
            "care_event_id": result.get("care_event_id"),
        }

    def start(self, *, conversation_id: str, message: str) -> dict[str, Any]:
        values = self.graph.invoke(
            {
                "conversation_id": conversation_id,
                "message": message,
                "workflow_version": APPROVAL_WORKFLOW_VERSION,
                "approval_expires_at": new_approval_expiry(),
            },
            config=self._config(conversation_id),
            durability="sync",
        )
        mark_checkpoint_thread(
            self.checkpointer,
            self._config(conversation_id)["configurable"]["thread_id"],
            "paused" if values.get("__interrupt__") else "completed",
        )
        return values["result"]

    def attach_pending(self, *, conversation_id: str, result: dict[str, Any]) -> None:
        """Create an interrupt for a pending draft created before graph migration."""
        if result["status"] not in self.PENDING_STATUSES:
            raise ValueError("Only a pending care action can be attached")
        values = self.graph.invoke(
            {
                "conversation_id": conversation_id,
                "workflow_version": APPROVAL_WORKFLOW_VERSION,
                "approval_expires_at": new_approval_expiry(),
                **self._result_update(result),
            },
            config=self._config(conversation_id),
            durability="sync",
        )
        if not values.get("__interrupt__"):
            raise RuntimeError("Care action did not create an approval interrupt")
        mark_checkpoint_thread(
            self.checkpointer,
            self._config(conversation_id)["configurable"]["thread_id"],
            "paused",
        )

    def ensure_pending(self, *, conversation_id: str, result: dict[str, Any]) -> None:
        """Arm a pre-existing pending draft once without resetting graph state."""
        snapshot = self.graph.get_state(self._config(conversation_id))
        if snapshot.values:
            return
        self.attach_pending(conversation_id=conversation_id, result=result)

    def resume(
        self, *, conversation_id: str, action: CareActionDecision
    ) -> dict[str, Any]:
        config = self._config(conversation_id)
        snapshot = self.graph.get_state(config)
        if not snapshot.values:
            raise LookupError(conversation_id)
        if snapshot.interrupts or snapshot.next:
            validate_resumable_workflow(snapshot.values)
        if not snapshot.interrupts:
            if snapshot.next:
                if snapshot.values.get("decision") != action:
                    raise RuntimeError("Care action has already been resolved")
                values = self.graph.invoke(None, config=config, durability="sync")
                mark_checkpoint_thread(
                    self.checkpointer,
                    config["configurable"]["thread_id"],
                    "paused" if values.get("__interrupt__") else "completed",
                )
                return values["result"]
            status = snapshot.values.get("status")
            matches = (action == "approved" and status == "completed") or (
                action == "rejected" and status == "cancelled"
            )
            if matches:
                mark_checkpoint_thread(
                    self.checkpointer,
                    config["configurable"]["thread_id"],
                    "completed",
                )
                return snapshot.values["result"]
            raise RuntimeError("Care action has already been resolved")
        values = self.graph.invoke(
            Command(resume={"action": action}), config=config, durability="sync"
        )
        mark_checkpoint_thread(
            self.checkpointer,
            config["configurable"]["thread_id"],
            "paused" if values.get("__interrupt__") else "completed",
        )
        return values["result"]
