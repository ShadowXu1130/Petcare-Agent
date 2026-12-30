"""Durable approval graph for calendar and email side effects."""

from collections.abc import Callable
from typing import Any, Literal, Protocol, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from backend.app.agent.checkpoint import mark_checkpoint_thread
from backend.app.db.repositories.conversation_repository import ConversationRepository
from backend.app.agent.workflow_policy import (
    APPROVAL_WORKFLOW_VERSION,
    new_approval_expiry,
    validate_resumable_workflow,
)


ExternalActionDecision = Literal["approved", "rejected"]


class ExternalActionResolver(Protocol):
    def __call__(
        self,
        operation_id: str,
        state: dict,
        household_id: str,
        *,
        approved: bool,
    ) -> Any: ...


class ExternalActionState(TypedDict, total=False):
    operation_id: str
    decision: ExternalActionDecision
    result: dict[str, Any]
    status: str
    workflow_version: str
    approval_expires_at: str


class ExternalActionApprovalGraph:
    """Pause before one explicitly approved calendar or email side effect."""

    THREAD_PREFIX = "external-action:"

    def __init__(
        self,
        *,
        household_id: str,
        action_kind: str,
        checkpointer: BaseCheckpointSaver,
        resolver: ExternalActionResolver,
        conversations: ConversationRepository | None = None,
        public_draft: Callable[[dict], dict] = dict,
    ) -> None:
        self.household_id = household_id
        self.checkpointer = checkpointer
        self.action_kind = action_kind
        self.resolver = resolver
        self.conversations = conversations or ConversationRepository()
        self.public_draft = public_draft

        builder = StateGraph(ExternalActionState)
        builder.add_node("prepare", self._prepare)
        builder.add_node("await_human", self._await_human)
        builder.add_node("execute", self._execute)
        builder.add_node("verify", self._verify)
        builder.add_edge(START, "prepare")
        builder.add_edge("prepare", "await_human")
        builder.add_edge("await_human", "execute")
        builder.add_edge("execute", "verify")
        builder.add_edge("verify", END)
        self.graph = builder.compile(checkpointer=checkpointer)

    def _config(self, operation_id: str) -> dict:
        return {
            "configurable": {
                "thread_id": (f"{self.THREAD_PREFIX}{self.action_kind}:{operation_id}"),
            }
        }

    def _load(self, operation_id: str) -> dict:
        state = self.conversations.get(operation_id, household_id=self.household_id)
        if state is None or state["draft"].get("kind") != self.action_kind:
            raise LookupError(operation_id)
        return state

    def _prepare(self, state: ExternalActionState) -> dict:
        persisted = self._load(state["operation_id"])
        if persisted["status"] != state["status"]:
            raise RuntimeError("External action changed before approval was armed")
        if self.public_draft(persisted["draft"]) != state["result"]["draft"]:
            raise RuntimeError(
                "External action draft changed before approval was armed"
            )
        return {}

    def _await_human(self, state: ExternalActionState) -> dict:
        decision = interrupt(
            {
                "kind": "external_action_approval",
                "action_kind": self.action_kind,
                "operation_id": state["operation_id"],
                "status": state["status"],
                "draft": state["result"]["draft"],
            }
        )
        action = decision.get("action") if isinstance(decision, dict) else None
        if action not in {"approved", "rejected"}:
            raise ValueError("External action decision must be approved or rejected")
        return {"decision": action}

    def _execute(self, state: ExternalActionState) -> dict:
        persisted = self._load(state["operation_id"])
        response = self.resolver(
            state["operation_id"],
            persisted,
            self.household_id,
            approved=state["decision"] == "approved",
        )
        result = (
            response.model_dump(mode="json")
            if hasattr(response, "model_dump")
            else dict(response)
        )
        return {"result": result, "status": result["status"]}

    def _verify(self, state: ExternalActionState) -> dict:
        persisted = self._load(state["operation_id"])
        result = state["result"]
        if persisted["status"] != result["status"]:
            raise RuntimeError("External action result does not match persisted state")
        if self.public_draft(persisted["draft"]) != result["draft"]:
            raise RuntimeError("External action draft does not match persisted state")
        return {"status": persisted["status"]}

    def start(self, *, operation_id: str, result: dict[str, Any]) -> dict[str, Any]:
        values = self.graph.invoke(
            {
                "operation_id": operation_id,
                "result": result,
                "status": result["status"],
                "workflow_version": APPROVAL_WORKFLOW_VERSION,
                "approval_expires_at": new_approval_expiry(),
            },
            config=self._config(operation_id),
            durability="sync",
        )
        if not values.get("__interrupt__"):
            raise RuntimeError("External action did not create an approval interrupt")
        mark_checkpoint_thread(
            self.checkpointer,
            self._config(operation_id)["configurable"]["thread_id"],
            "paused",
        )
        return values["result"]

    def resume(
        self, *, operation_id: str, action: ExternalActionDecision
    ) -> dict[str, Any]:
        config = self._config(operation_id)
        snapshot = self.graph.get_state(config)
        if not snapshot.values:
            raise LookupError(operation_id)
        if snapshot.interrupts or snapshot.next:
            validate_resumable_workflow(snapshot.values)
        if not snapshot.interrupts:
            if snapshot.next:
                if snapshot.values.get("decision") != action:
                    raise RuntimeError("External action has already been resolved")
                values = self.graph.invoke(None, config=config, durability="sync")
                mark_checkpoint_thread(
                    self.checkpointer,
                    config["configurable"]["thread_id"],
                    "completed",
                )
                return values["result"]
            if snapshot.values.get("decision") == action:
                mark_checkpoint_thread(
                    self.checkpointer,
                    config["configurable"]["thread_id"],
                    "completed",
                )
                return snapshot.values["result"]
            raise RuntimeError("External action has already been resolved")
        values = self.graph.invoke(
            Command(resume={"action": action}), config=config, durability="sync"
        )
        mark_checkpoint_thread(
            self.checkpointer,
            config["configurable"]["thread_id"],
            "completed",
        )
        return values["result"]
