"""Helpers for emitting compact, privacy-conscious JSON log events."""

import json
import logging
from typing import Any

from backend.app.observability.tracing import current_trace


def log_event(
    logger: logging.Logger,
    event: str,
    *,
    level: int = logging.INFO,
    **fields: Any,
) -> None:
    """Write one JSON object without exception text, prompts, or credentials."""

    trace = current_trace()
    trace_fields = {
        key: value
        for key, value in {
            "trace_id": trace.trace_id,
            "span_id": trace.span_id,
            "parent_span_id": trace.parent_span_id,
            "span_name": trace.span_name,
        }.items()
        if value is not None and key not in fields
    }
    logger.log(
        level,
        json.dumps(
            {"event": event, **trace_fields, **fields},
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ),
    )
