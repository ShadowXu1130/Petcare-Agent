"""Shared execution limits for a complete Agent request."""

import asyncio
from contextlib import aclosing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from decimal import Decimal
from functools import wraps
from typing import Literal

from backend.app.observability.traffic import count_operation
from backend.app.agent.decision_summary import model_memory_references
from backend.app.services.model_adapter import MCPAgentError


class ModelCallBudgetExceeded(MCPAgentError):
    pass


class MCPAttemptBudgetExceeded(MCPAgentError):
    pass


@dataclass
class RunBudget:
    deadline: float
    remaining_model_calls: int
    remaining_tool_calls: int
    remaining_model_tokens: int
    remaining_mcp_attempts: int
    remaining_estimated_cost: Decimal | None = None
    household_id: str | None = None
    shared_reads: dict[str, asyncio.Future] = field(default_factory=dict)
    memory_sources: list[dict] = field(default_factory=list)

    def check_model_call(self, tokens: int, cost: Decimal) -> None:
        if self.remaining_model_calls <= 0:
            raise ModelCallBudgetExceeded(
                "The agent reached its request model-call limit."
            )
        if tokens > self.remaining_model_tokens:
            raise ModelCallBudgetExceeded(
                "The agent reached its estimated request token budget."
            )
        if self.remaining_estimated_cost is not None:
            if cost > self.remaining_estimated_cost:
                raise ModelCallBudgetExceeded(
                    "The agent reached its estimated model cost budget."
                )

    def reserve_model_call(self, tokens: int, cost: Decimal) -> None:
        self.check_model_call(tokens, cost)
        if self.remaining_estimated_cost is not None:
            self.remaining_estimated_cost -= cost
        # No await between checking and decrementing: sibling tasks share this budget.
        self.remaining_model_calls -= 1
        self.remaining_model_tokens -= tokens


_active_budget: ContextVar[RunBudget | None] = ContextVar(
    "agent_run_budget", default=None
)
_specialist_budget: ContextVar[RunBudget | None] = ContextVar(
    "agent_specialist_budget", default=None
)


def budget_household() -> str | None:
    budget = _active_budget.get()
    return budget.household_id if budget is not None else None


def note_model_memories(messages: list[dict]) -> None:
    budget = _active_budget.get()
    if budget is None:
        return
    for reference in model_memory_references(messages):
        if reference not in budget.memory_sources:
            budget.memory_sources.append(reference)


def remaining_run_seconds() -> float:
    budget = _active_budget.get()
    return (
        max(0.0, budget.deadline - asyncio.get_running_loop().time())
        if budget is not None
        else float("inf")
    )


def reserve_model_call(tokens: int = 0, cost: Decimal = Decimal(0)) -> None:
    budget = _active_budget.get()
    if budget is not None:
        budget.check_model_call(tokens, cost)
    if (child := _specialist_budget.get()) is not None:
        child.reserve_model_call(tokens, cost)
    if budget is not None:
        budget.reserve_model_call(tokens, cost)


def specialist_budget_pair(
    execution: Literal["parallel", "sequential"] = "parallel",
) -> tuple[RunBudget | None, RunBudget | None]:
    parent = _active_budget.get()
    if parent is None:
        return None, None
    model_calls = max(0, parent.remaining_model_calls - 1)
    model_tokens = (
        parent.remaining_model_tokens
        * model_calls
        // max(1, parent.remaining_model_calls)
    )
    resources = (
        model_calls,
        parent.remaining_tool_calls,
        model_tokens,
        parent.remaining_mcp_attempts,
    )

    def first_share(total: int) -> int:
        if execution == "sequential" and total >= 2:
            return min(total - 1, (total * 3 + 4) // 5)
        return (total + 1) // 2

    household = tuple(first_share(value) for value in resources)
    knowledge = tuple(
        value - share for value, share in zip(resources, household, strict=True)
    )
    return RunBudget(parent.deadline, *household), RunBudget(
        parent.deadline, *knowledge
    )


@contextmanager
def specialist_budget(quota: RunBudget | None):
    token = _specialist_budget.set(quota)
    try:
        yield
    finally:
        _specialist_budget.reset(token)


def reserve_tool_batch(count: int) -> None:
    budget = _active_budget.get()
    if budget is None:
        return
    child = _specialist_budget.get()
    if count > budget.remaining_tool_calls or (
        child is not None and count > child.remaining_tool_calls
    ):
        raise MCPAgentError(
            "This batch exceeds the remaining request tool-call budget."
        )
    budget.remaining_tool_calls -= count
    if child is not None:
        child.remaining_tool_calls -= count


def reserve_mcp_attempt() -> None:
    budget = _active_budget.get()
    if budget is None:
        return
    child = _specialist_budget.get()
    if budget.remaining_mcp_attempts <= 0 or (
        child is not None and child.remaining_mcp_attempts <= 0
    ):
        raise MCPAttemptBudgetExceeded(
            "The agent reached its request MCP attempt limit."
        )
    budget.remaining_mcp_attempts -= 1
    if child is not None:
        child.remaining_mcp_attempts -= 1


def remaining_mcp_retry_seconds() -> float:
    budget = _active_budget.get()
    if budget is None:
        return float("inf")
    child = _specialist_budget.get()
    if budget.remaining_mcp_attempts <= 0 or (
        child is not None and child.remaining_mcp_attempts <= 0
    ):
        return 0.0
    return budget.deadline - asyncio.get_running_loop().time()


async def shared_read(key: str, operation):
    """Share an identical authorized read among specialists in one request."""
    budget = _active_budget.get()
    if budget is None:
        return await operation()
    if (future := budget.shared_reads.get(key)) is not None:
        count_operation("shared_read_hit")
        return await asyncio.shield(future)
    future = asyncio.get_running_loop().create_future()
    budget.shared_reads[key] = future
    try:
        result = await operation()
    except BaseException as exc:
        budget.shared_reads.pop(key, None)
        if isinstance(exc, asyncio.CancelledError):
            future.cancel()
        else:
            future.set_exception(exc)
            future.exception()
        raise
    else:
        future.set_result(result)
        return result


def _new_budget(agent, household_id: str | None) -> RunBudget:
    return RunBudget(
        asyncio.get_running_loop().time() + agent.run_timeout_seconds,
        agent.max_request_model_calls,
        agent.max_request_tool_calls,
        agent.max_request_model_tokens,
        agent.max_request_mcp_attempts,
        getattr(agent, "max_estimated_model_cost", None),
        household_id,
    )


def bound_request(method):
    @wraps(method)
    async def wrapped(agent, *args, **kwargs):
        if _active_budget.get() is not None:
            return await method(agent, *args, **kwargs)
        budget = _new_budget(agent, kwargs.get("household_id"))
        token = _active_budget.set(budget)
        try:
            async with asyncio.timeout_at(budget.deadline):
                result = await method(agent, *args, **kwargs)
                if isinstance(result, dict) and budget.memory_sources:
                    return {**result, "memory_sources": budget.memory_sources}
                return result
        except TimeoutError as exc:
            raise MCPAgentError(
                "The agent request exceeded its total deadline."
            ) from exc
        finally:
            _active_budget.reset(token)

    return wrapped


def bound_stream(method):
    @wraps(method)
    async def wrapped(agent, *args, **kwargs):
        budget = _active_budget.get()
        async with aclosing(method(agent, *args, **kwargs)) as events:
            if budget is not None:
                async for event in events:
                    yield event
                return
            budget = _new_budget(agent, kwargs.get("household_id"))
            while True:
                # Never suspend an active timeout across a yield to the SSE consumer.
                token = _active_budget.set(budget)
                try:
                    async with asyncio.timeout_at(budget.deadline):
                        event = await anext(events)
                except StopAsyncIteration:
                    return
                except TimeoutError as exc:
                    raise MCPAgentError(
                        "The agent request exceeded its total deadline."
                    ) from exc
                finally:
                    _active_budget.reset(token)
                if (
                    isinstance(event, dict)
                    and event.get("event") == "done"
                    and budget.memory_sources
                ):
                    event = {**event, "memory_sources": budget.memory_sources}
                yield event

    return wrapped
