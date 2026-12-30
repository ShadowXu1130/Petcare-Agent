"""Privacy-conscious trace context with optional OpenTelemetry integration."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from time import perf_counter
from typing import Iterator
from uuid import uuid4

from opentelemetry import trace


_trace_id: ContextVar[str | None] = ContextVar("petcare_trace_id", default=None)
_span_id: ContextVar[str | None] = ContextVar("petcare_span_id", default=None)
_parent_span_id: ContextVar[str | None] = ContextVar(
    "petcare_parent_span_id", default=None
)
_span_name: ContextVar[str | None] = ContextVar("petcare_span_name", default=None)


@dataclass(frozen=True)
class TraceSnapshot:
    trace_id: str | None
    span_id: str | None
    parent_span_id: str | None
    span_name: str | None


def bind_trace(trace_id: str | None = None) -> str:
    value = trace_id or uuid4().hex
    _trace_id.set(value)
    _span_id.set(None)
    _parent_span_id.set(None)
    _span_name.set(None)
    return value


def current_trace() -> TraceSnapshot:
    return TraceSnapshot(
        _trace_id.get(), _span_id.get(), _parent_span_id.get(), _span_name.get()
    )


@contextmanager
def linked_trace(trace_id: str | None, parent_span_id: str | None = None):
    trace_token = _trace_id.set(trace_id or uuid4().hex)
    parent_token = _span_id.set(parent_span_id)
    try:
        yield
    finally:
        _span_id.reset(parent_token)
        _trace_id.reset(trace_token)


@contextmanager
def trace_span(name: str, **attributes: str | int | float | bool) -> Iterator[dict]:
    if _trace_id.get() is None:
        bind_trace()
    parent_span_id = _span_id.get()
    span_id = uuid4().hex[:16]
    id_token = _span_id.set(span_id)
    parent_token = _parent_span_id.set(parent_span_id)
    name_token = _span_name.set(name)
    tracer = trace.get_tracer("petcare-agent")
    started = perf_counter()
    try:
        with tracer.start_as_current_span(name) as otel_span:
            for key, value in attributes.items():
                otel_span.set_attribute(key, value)
            yield {
                "trace_id": _trace_id.get(),
                "span_id": span_id,
                "parent_span_id": parent_span_id,
                "span_name": name,
            }
    finally:
        attributes["duration_ms"] = round((perf_counter() - started) * 1000, 2)
        _span_id.reset(id_token)
        _parent_span_id.reset(parent_token)
        _span_name.reset(name_token)
