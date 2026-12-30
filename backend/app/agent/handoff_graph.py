"""Durable human handoff interrupt used before opening application workflows."""

from typing import Literal, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from backend.app.agent.checkpoint import amark_checkpoint_thread


HandoffDecision = Literal["opened", "cancelled"]


class HandoffState(TypedDict, total=False):
    workflow: str
    selected_tools: list[str]
    decision: HandoffDecision
    status: HandoffDecision


class WorkflowHandoffGraph:
    """Pause a workflow handoff until the client reports opened or cancelled."""

    THREAD_PREFIX = "handoff:"

    def __init__(self, *, checkpointer: BaseCheckpointSaver) -> None:
        self.checkpointer = checkpointer
        builder = StateGraph(HandoffState)
        builder.add_node("await_human", self._await_human)
        builder.add_node("finalize", self._finalize)
        builder.add_edge(START, "await_human")
        builder.add_edge("await_human", "finalize")
        builder.add_edge("finalize", END)
        self.graph = builder.compile(checkpointer=checkpointer)

    @staticmethod
    def _config(request_id: str) -> dict:
        return {
            "configurable": {
                "thread_id": f"{WorkflowHandoffGraph.THREAD_PREFIX}{request_id}"
            }
        }

    @staticmethod
    def _await_human(state: HandoffState) -> dict:
        decision = interrupt(
            {
                "kind": "workflow_handoff",
                "workflow": state["workflow"],
            }
        )
        action = decision.get("action") if isinstance(decision, dict) else None
        if action not in {"opened", "cancelled"}:
            raise ValueError("Workflow handoff action must be opened or cancelled")
        return {"decision": action}

    @staticmethod
    def _finalize(state: HandoffState) -> dict:
        return {"status": state["decision"]}

    async def start(
        self, *, request_id: str, workflow: str, selected_tools: list[str]
    ) -> dict:
        result = await self.graph.ainvoke(
            {"workflow": workflow, "selected_tools": selected_tools},
            config=self._config(request_id),
            durability="sync",
        )
        interrupts = result.get("__interrupt__", [])
        if not interrupts:
            raise RuntimeError("Workflow handoff did not create an interrupt")
        await amark_checkpoint_thread(
            self.checkpointer,
            self._config(request_id)["configurable"]["thread_id"],
            "paused",
        )
        return {
            "request_id": request_id,
            "interrupt_id": interrupts[0].id,
            "workflow": workflow,
            "status": "paused",
        }

    async def resume(self, *, request_id: str, action: HandoffDecision) -> dict:
        config = self._config(request_id)
        snapshot = await self.graph.aget_state(config)
        if not snapshot.values:
            raise LookupError(request_id)
        if not snapshot.interrupts:
            status = snapshot.values.get("status")
            if status == action:
                await amark_checkpoint_thread(
                    self.checkpointer,
                    config["configurable"]["thread_id"],
                    "completed",
                )
                return dict(snapshot.values)
            raise RuntimeError("Workflow handoff has already been resolved")
        result = await self.graph.ainvoke(
            Command(resume={"action": action}), config=config, durability="sync"
        )
        await amark_checkpoint_thread(
            self.checkpointer, config["configurable"]["thread_id"], "completed"
        )
        return result
