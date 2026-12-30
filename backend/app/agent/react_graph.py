"""LangGraph orchestration for the bounded MCP ReAct workflow.

The graph intentionally owns orchestration only. Provider calls, MCP execution,
allowlists, result sanitization, and authorization remain in the application
service so the graph cannot widen its own permissions.
"""

import asyncio
import hashlib
import inspect
import json
from collections.abc import Awaitable, Callable
from typing import Any, Literal, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Durability

from backend.app.agent.checkpoint import amark_checkpoint_thread
from backend.app.agent.run_budget import ModelCallBudgetExceeded
from backend.app.agent.tool_observation import observation_content
from backend.app.services.model_adapter import (
    MCPAgentError,
    ModelOutputTruncated,
    unpack_graph_model_errors,
)


AgentSpecialist = Literal["knowledge", "records"]
ModelCall = Callable[[list[dict[str, Any]], str], Awaitable[dict[str, Any]]]
ToolBatch = Callable[
    [list[dict[str, Any]], int],
    Awaitable[
        tuple[
            list[dict[str, Any]],
            list[str],
            list[tuple[str, Any]],
            int,
        ]
    ],
]
Finalizer = Callable[[dict[str, Any], list[str], list[tuple[str, Any]]], dict[str, Any]]


class ReActState(TypedDict, total=False):
    """Explicit state passed between the bounded ReAct nodes."""

    specialist: AgentSpecialist
    messages: list[dict[str, Any]]
    assistant_message: dict[str, Any]
    requested_calls: list[dict[str, Any]]
    requested_tool_call_count: int
    selected_tools: list[str]
    tool_outputs: list[tuple[str, Any]]
    tool_round_count: int
    model_call_count: int
    last_tool_output_count: int
    requested_call_fingerprints: list[str]
    previous_call_fingerprints: list[str]
    repeated_request_count: int
    observation_fingerprints: list[str]
    tool_error_counts: dict[str, int]
    repair_available: bool
    evidence_sufficient: bool
    model_incomplete: Literal["output_truncated", "model_call_budget"]
    no_progress_rounds: int
    cancelled: bool
    stop_reason: str
    final_result: dict[str, Any]
    recovery_contract: str
    task_state: "ReadTaskState"


class ReadTaskState(TypedDict):
    goal: str
    constraints: list[str]
    specialist: str
    referenced_sources: list[str]
    browser_timezone: str | None
    workflow_enabled: bool


def materialize_model_messages(state: ReActState) -> list[dict[str, Any]]:
    """Expand internal tool-result references only at the model boundary."""
    outputs = state.get("tool_outputs", [])
    messages = []
    for message in state["messages"]:
        if message.get("role") == "tool" and "_tool_result_index" in message:
            restored = dict(message)
            index = restored.pop("_tool_result_index")
            output = outputs[index][1]
            structured = restored.pop("_structured_observation", False)
            restored["content"] = (
                observation_content(output)
                if structured
                else json.dumps(output, ensure_ascii=False)
            )
            messages.append(restored)
        else:
            messages.append(message)
    return messages


class BoundedReActGraph:
    """Compile a model/action/observation loop with an application finalizer."""

    def __init__(
        self,
        *,
        call_model: ModelCall,
        execute_tools: ToolBatch,
        finalize: Finalizer,
        initial_tool_choice: str,
        max_tool_calls: int,
        max_model_calls: int | None = None,
        max_tool_rounds: int | None = None,
        max_no_progress_rounds: int = 1,
        max_repeated_requests: int = 1,
        continue_after_tools: Callable[[ReActState], bool] | None = None,
        has_enough_evidence: Callable[[ReActState], bool] | None = None,
        fallback: Finalizer | None = None,
        compact_tool_messages: bool = False,
    ) -> None:
        if max_tool_calls < 1:
            raise ValueError("max_tool_calls must be at least 1")
        if max_model_calls is not None and max_model_calls < 1:
            raise ValueError("max_model_calls must be at least 1")
        if max_tool_rounds is not None and max_tool_rounds < 1:
            raise ValueError("max_tool_rounds must be at least 1")
        if max_no_progress_rounds < 1:
            raise ValueError("max_no_progress_rounds must be at least 1")
        if max_repeated_requests < 1:
            raise ValueError("max_repeated_requests must be at least 1")
        self._call_model = call_model
        self._execute_tools = execute_tools
        self._finalize = finalize
        self._initial_tool_choice = initial_tool_choice
        self._max_tool_calls = max_tool_calls
        self._max_model_calls = max_model_calls or max_tool_calls + 1
        self._max_tool_rounds = max_tool_rounds or max_tool_calls
        self._max_no_progress_rounds = max_no_progress_rounds
        self._max_repeated_requests = max_repeated_requests
        self._continue_after_tools = continue_after_tools
        self._has_enough_evidence = has_enough_evidence
        self._fallback = fallback or finalize
        self._compact_tool_messages = compact_tool_messages
        self.graph = self._compile()

    def _compile(self):
        builder = StateGraph(ReActState)
        builder.add_node("model", self._model_node)
        builder.add_node("tools", self._tools_node)
        builder.add_node("finalize", self._finalize_node)
        builder.add_node("fallback", self._fallback_node)
        builder.add_conditional_edges(
            START,
            self._start_route,
            {"model": "model", "fallback": "fallback"},
        )
        builder.add_conditional_edges(
            "model",
            self._after_model,
            {"tools": "tools", "finalize": "finalize", "fallback": "fallback"},
        )
        builder.add_conditional_edges(
            "tools",
            self._after_tools,
            {"model": "model", "finalize": "finalize", "fallback": "fallback"},
        )
        builder.add_edge("finalize", END)
        builder.add_edge("fallback", END)
        return builder.compile()

    @staticmethod
    def _start_route(state: ReActState) -> Literal["model", "fallback"]:
        return "fallback" if state.get("cancelled") else "model"

    async def _model_node(self, state: ReActState) -> dict[str, Any]:
        tool_choice = (
            self._initial_tool_choice
            if state.get("assistant_message") is None
            else "auto"
        )
        try:
            assistant_message = await self._call_model(
                materialize_model_messages(state), tool_choice
            )
        except (ModelOutputTruncated, ModelCallBudgetExceeded) as exc:
            if not state.get("tool_outputs"):
                raise
            return {
                "assistant_message": {"role": "assistant", "content": None},
                "requested_calls": [],
                "model_incomplete": (
                    "output_truncated"
                    if isinstance(exc, ModelOutputTruncated)
                    else "model_call_budget"
                ),
            }
        requested_calls = assistant_message.get("tool_calls") or []
        fingerprints = self._call_fingerprints(requested_calls)
        previous = state.get("requested_call_fingerprints", [])
        count = state.get("last_tool_output_count", 0)
        can_retry_menu = (
            bool(count)
            and state.get("repair_available")
            and any(
                isinstance(output, dict) and output.get("error") == "tool_not_offered"
                for _, output in state.get("tool_outputs", [])[-count:]
            )
        )
        repeated_request_count = (
            state.get("repeated_request_count", 0) + 1
            if fingerprints and fingerprints == previous and not can_retry_menu
            else 0
        )
        return {
            "assistant_message": assistant_message,
            "requested_calls": requested_calls,
            "model_call_count": state.get("model_call_count", 0) + 1,
            "previous_call_fingerprints": previous,
            "requested_call_fingerprints": fingerprints,
            "repeated_request_count": repeated_request_count,
        }

    def _after_model(self, state: ReActState) -> str:
        if state.get("cancelled"):
            return "fallback"
        if not state.get("requested_calls"):
            return "finalize"
        if state.get("repeated_request_count", 0) >= self._max_repeated_requests:
            return "fallback"
        if state.get("requested_tool_call_count", 0) >= self._max_tool_calls:
            return "fallback"
        remaining = self._max_tool_calls - state.get("requested_tool_call_count", 0)
        if len(state.get("requested_calls", [])) > remaining:
            return "fallback"
        if state.get("tool_round_count", 0) >= self._max_tool_rounds:
            return "fallback"
        if state.get("model_call_count", 0) >= self._max_model_calls:
            return "fallback"
        return "tools"

    def _after_tools(self, state: ReActState) -> str:
        if state.get("cancelled"):
            return "fallback"
        if state.get(
            "no_progress_rounds", 0
        ) >= self._max_no_progress_rounds and not state.get("repair_available"):
            return "fallback"
        if state.get("evidence_sufficient"):
            return "finalize"
        if self._continue_after_tools is None:
            return "model"
        return "model" if self._continue_after_tools(state) else "fallback"

    async def _tools_node(self, state: ReActState) -> dict[str, Any]:
        messages, selected_tools, tool_outputs, call_count = await self._execute_tools(
            state["requested_calls"],
            state.get("requested_tool_call_count", 0),
        )
        assistant_message = state["assistant_message"]
        if len(messages) < len(state["requested_calls"]):
            # Every provider tool call must have a matching tool response. Keep the
            # assistant message aligned when the application budget truncates a batch.
            assistant_message = {
                **assistant_message,
                "tool_calls": state["requested_calls"][: len(messages)],
            }
        error_counts = dict(state.get("tool_error_counts", {}))
        repair_available = False
        observations = []
        for name, output in tool_outputs:
            if isinstance(output, dict) and isinstance(output.get("error"), str):
                key = f"{name}:{output['error']}"
                error_counts[key] = error_counts.get(key, 0) + 1
                repair_available |= (
                    output.get("retryable") is True and error_counts[key] == 1
                )
                continue
            observations.extend(self._evidence_fingerprints(name, output))

        previous_observations = set(state.get("observation_fingerprints", []))
        made_progress = bool(observations) and any(
            item not in previous_observations for item in observations
        )
        outputs = [*state.get("tool_outputs", []), *tool_outputs]
        if self._compact_tool_messages:
            by_content = {
                json.dumps(output, ensure_ascii=False): index
                for index, (_, output) in enumerate(outputs)
            }
            by_observation = {
                observation_content(output): index
                for index, (_, output) in enumerate(outputs)
            }
            compacted = []
            for message in messages:
                content = message.get("content")
                index = by_content.get(content) if isinstance(content, str) else None
                structured = False
                if index is None and isinstance(content, str):
                    index = by_observation.get(content)
                    structured = index is not None
                if message.get("role") == "tool" and index is not None:
                    message = {**message, "_tool_result_index": index}
                    if structured:
                        message["_structured_observation"] = True
                    message.pop("content")
                compacted.append(message)
            messages = compacted
        updates = {
            "messages": [*state["messages"], assistant_message, *messages],
            "selected_tools": [*state.get("selected_tools", []), *selected_tools],
            "tool_outputs": outputs,
            "requested_tool_call_count": call_count,
            "tool_round_count": state.get("tool_round_count", 0) + 1,
            "last_tool_output_count": len(tool_outputs),
            "tool_error_counts": error_counts,
            "repair_available": repair_available,
            "observation_fingerprints": [
                *state.get("observation_fingerprints", []),
                *observations,
            ],
            "no_progress_rounds": (
                0 if made_progress else state.get("no_progress_rounds", 0) + 1
            ),
        }
        if self._has_enough_evidence is not None:
            updates["evidence_sufficient"] = self._has_enough_evidence(
                {**state, **updates}
            )
        return updates

    async def _finalize_node(self, state: ReActState) -> dict[str, Any]:
        stop_reason = self._stop_reason(state)
        result = self._finalize(
            state.get("assistant_message", {"role": "assistant", "content": None}),
            state.get("selected_tools", []),
            state.get("tool_outputs", []),
        )
        if inspect.isawaitable(result):
            result = await result
        return {
            "stop_reason": stop_reason,
            "final_result": result,
        }

    async def _fallback_node(self, state: ReActState) -> dict[str, Any]:
        stop_reason = self._stop_reason(state)
        result = self._fallback(
            state.get("assistant_message", {"role": "assistant", "content": None}),
            state.get("selected_tools", []),
            state.get("tool_outputs", []),
        )
        if inspect.isawaitable(result):
            result = await result
        return {"stop_reason": stop_reason, "final_result": result}

    def _stop_reason(self, state: ReActState) -> str:
        if state.get("cancelled"):
            return "cancelled"
        if state.get("model_incomplete"):
            return state["model_incomplete"]
        if state.get("evidence_sufficient"):
            return "evidence_sufficient"
        if state.get("repeated_request_count", 0) >= self._max_repeated_requests:
            return "repeated_tool_request"
        if (
            state.get("requested_calls")
            and state.get("no_progress_rounds", 0) >= self._max_no_progress_rounds
            and not state.get("repair_available")
        ):
            return "no_progress"
        remaining = self._max_tool_calls - state.get("requested_tool_call_count", 0)
        if state.get("requested_calls") and (
            remaining <= 0 or len(state["requested_calls"]) > remaining
        ):
            return "tool_call_budget"
        if state.get("tool_round_count", 0) >= self._max_tool_rounds and state.get(
            "requested_calls"
        ):
            return "tool_round_budget"
        if state.get("model_call_count", 0) >= self._max_model_calls and state.get(
            "requested_calls"
        ):
            return "model_call_budget"
        return "model_final"

    @staticmethod
    def _call_fingerprints(calls: list[dict[str, Any]]) -> list[str]:
        fingerprints: list[str] = []
        for call in calls:
            function = call.get("function") if isinstance(call, dict) else None
            function = function if isinstance(function, dict) else {}
            arguments: Any = function.get("arguments", {})
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except json.JSONDecodeError:
                    arguments = arguments.strip()
            fingerprints.append(
                BoundedReActGraph._fingerprint(
                    {"name": function.get("name"), "arguments": arguments}
                )
            )
        return fingerprints

    @staticmethod
    def _evidence_fingerprints(name: str, output: Any) -> list[str]:
        rows = output if isinstance(output, list) else None
        if isinstance(output, dict):
            rows = next(
                (
                    output[key]
                    for key in ("events", "pets", "results", "clinics", "passages")
                    if isinstance(output.get(key), list)
                ),
                None,
            )
        if rows is None:
            rows = [output] if output else []
        # A completed empty lookup is useful once (distinct from a tool error).
        evidence_ids = {
            "list_care_events": ("id", "event_id"),
            "summarize_care_events": ("id", "event_id"),
            "list_pets": ("id", "pet_id"),
            "search_knowledge": ("chunk_id",),
            "get_knowledge_source": ("chunk_id",),
            "search_vet_clinics": ("poi_id", "id"),
        }
        keys = evidence_ids.get(name, ())
        return [
            BoundedReActGraph._fingerprint(
                {
                    "tool": name,
                    "evidence": next((row[key] for key in keys if row.get(key)), row)
                    if isinstance(row, dict)
                    else row,
                }
            )
            for row in (rows or ([None] if isinstance(output, (list, dict)) else []))
        ]

    @staticmethod
    def _fingerprint(value: Any) -> str:
        canonical = json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class SpecialistExecutionGraph:
    """Run one already-selected specialist with checkpoint and deadline policy."""

    def __init__(
        self,
        *,
        react_graph: BoundedReActGraph,
        specialist: AgentSpecialist,
        checkpointer: BaseCheckpointSaver | None = None,
        timeout_seconds: float | None = None,
        recursion_limit: int = 25,
        durability: Durability = "async",
    ) -> None:
        if timeout_seconds is not None and timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be greater than 0")
        if recursion_limit < 1:
            raise ValueError("recursion_limit must be at least 1")
        self._react_graph = react_graph.graph
        self._specialist = specialist
        self._checkpointer = checkpointer
        self._timeout_seconds = timeout_seconds
        self._recursion_limit = recursion_limit
        self._durability = durability
        self.graph = self._compile()

    def _compile(self):
        builder = StateGraph(ReActState)
        builder.add_node("supervisor", self._supervisor_node)
        builder.add_node("knowledge_agent", self._react_graph)
        builder.add_node("records_agent", self._react_graph)
        builder.add_edge(START, "supervisor")
        builder.add_conditional_edges(
            "supervisor",
            self._route,
            {
                "knowledge": "knowledge_agent",
                "records": "records_agent",
            },
        )
        builder.add_edge("knowledge_agent", END)
        builder.add_edge("records_agent", END)
        return builder.compile(checkpointer=self._checkpointer)

    def _supervisor_node(self, _: ReActState) -> dict[str, AgentSpecialist]:
        return {"specialist": self._specialist}

    @staticmethod
    def _route(state: ReActState) -> AgentSpecialist:
        return state["specialist"]

    async def ainvoke(
        self, state: ReActState, *, thread_id: str | None = None, recover: bool = False
    ) -> ReActState:
        config: dict[str, Any] = {"recursion_limit": self._recursion_limit}
        if thread_id:
            config["configurable"] = {"thread_id": thread_id}
        invocation = state
        if recover:
            if (
                not thread_id
                or self._checkpointer is None
                or self._durability != "sync"
            ):
                raise ValueError(
                    "Read recovery requires synchronous durable checkpoints."
                )
            checkpoint = await self.graph.aget_state(config)
            if checkpoint.values:
                if (
                    checkpoint.values.get("recovery_contract")
                    != state["recovery_contract"]
                ):
                    raise IncompatibleReadCheckpoint(
                        "The read task's execution contract has changed."
                    )
                if checkpoint.values.get("final_result") and not checkpoint.next:
                    await amark_checkpoint_thread(
                        self._checkpointer, thread_id, "completed"
                    )
                    return checkpoint.values
                invocation = None
        succeeded = False
        try:
            with unpack_graph_model_errors():
                async with asyncio.timeout(self._timeout_seconds):
                    result = await self.graph.ainvoke(
                        invocation,
                        config=config,
                        durability=self._durability if thread_id else None,
                    )
            succeeded = True
            return result
        finally:
            if thread_id:
                await amark_checkpoint_thread(
                    self._checkpointer,
                    thread_id,
                    "paused" if recover and not succeeded else "completed",
                )


class IncompatibleReadCheckpoint(MCPAgentError):
    """Saved reads can resume only under the same graph and tool contract."""


class InvalidatedReadEvidence(IncompatibleReadCheckpoint):
    """A suspended read used evidence that has since changed or been revoked."""


# Compatibility for callers created before the real top-level Supervisor graph
# moved to ``agent.supervisor.MultiAgentSupervisorGraph``.
PetCareSupervisorGraph = SpecialistExecutionGraph
