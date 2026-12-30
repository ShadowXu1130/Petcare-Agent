"""Counters for logical operations and physical dependency traffic."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import logging
import re
from time import perf_counter
from uuid import uuid4

from opentelemetry import metrics

from backend.app.observability.events import log_event
from backend.app.observability.tracing import current_trace, trace_span


logger = logging.getLogger(__name__)
meter = metrics.get_meter("petcare-agent")
physical = meter.create_counter("petcare.dependency.attempts")
latency = meter.create_histogram("petcare.dependency.duration", unit="ms")
logical = meter.create_counter("petcare.agent.operations")
_active_skill: ContextVar[tuple[str, str] | None] = ContextVar(
    "skill_traffic", default=None
)
_active_remote: ContextVar["RemoteTally | None"] = ContextVar(
    "mcp_downstream", default=None
)


@dataclass
class RemoteTally:
    limit: int
    calls: dict[str, int] = field(default_factory=dict)


@contextmanager
def skill_scope(value: tuple[str, str] | None):
    token = _active_skill.set(value)
    try:
        yield
    finally:
        _active_skill.reset(token)


def skill_loaded(name: str) -> tuple[str, str]:
    value = (name, uuid4().hex)
    with skill_scope(value):
        count_operation("skill_loaded")
    return value


def _fields() -> dict:
    skill = _active_skill.get()
    return {"skill_id": skill[0], "skill_run_id": skill[1]} if skill else {}


def count_operation(operation: str, *, count: int = 1, write_log: bool = True) -> None:
    fields = _fields()
    attributes = {"operation": operation, "skill_id": fields.get("skill_id", "none")}
    logical.add(count, attributes)
    if write_log:
        log_event(
            logger,
            "agent_traffic_operation",
            operation=operation,
            count=count,
            **fields,
        )


@contextmanager
def dependency_attempt(service: str):
    remote = _active_remote.get()
    if remote is not None:
        if sum(remote.calls.values()) >= remote.limit:
            raise TimeoutError("MCP downstream attempt budget exceeded.")
        remote.calls[service] = remote.calls.get(service, 0) + 1
    fields = _fields()
    started = perf_counter()
    status = "ok"
    with trace_span("dependency.request", service=service):
        try:
            yield
        except BaseException as exc:
            status = (
                "cancelled"
                if type(exc).__name__ in {"CancelledError", "GeneratorExit"}
                else "error"
            )
            raise
        finally:
            duration = round((perf_counter() - started) * 1000, 2)
            attributes = {
                "service": service,
                "status": status,
                "skill_id": fields.get("skill_id", "none"),
            }
            physical.add(1, attributes)
            latency.record(duration, attributes)
            log_event(
                logger,
                "dependency_attempt",
                service=service,
                status=status,
                duration_ms=duration,
                **fields,
            )


def mcp_trace_metadata() -> dict:
    trace = current_trace()
    fields = _fields()
    if trace.trace_id:
        fields["trace_id"] = trace.trace_id
    if trace.span_id:
        fields["parent_span_id"] = trace.span_id
    return {"com.petcare/trace": fields} if fields else {}


def incoming_mcp_trace(meta: dict | None) -> tuple[dict, tuple[str, str] | None]:
    raw = (meta or {}).get("com.petcare/trace")
    if not isinstance(raw, dict):
        return {}, None
    trace = {
        key: raw[key]
        for key, size in (("trace_id", 32), ("parent_span_id", 16))
        if isinstance(raw.get(key), str)
        and re.fullmatch(f"[a-f0-9]{{{size}}}", raw[key])
    }
    skill = None
    if (
        raw.get("skill_id") == "pet_health_report"
        and isinstance(raw.get("skill_run_id"), str)
        and re.fullmatch("[a-f0-9]{32}", raw["skill_run_id"])
    ):
        skill = raw["skill_id"], raw["skill_run_id"]
    return trace, skill


def measuring_remote_call() -> bool:
    return _active_remote.get() is not None


@contextmanager
def remote_tally(limit: int):
    tally = RemoteTally(limit)
    token = _active_remote.set(tally)
    try:
        yield tally
    finally:
        _active_remote.reset(token)
