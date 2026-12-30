"""Bound and sanitize tool data before it enters prompts or artifacts."""

import json
import re
from typing import Any

from backend.app.observability.traffic import count_operation
from backend.app.retrieval.content_security import inspect_external_content
from backend.app.services.tool_artifacts import save_tool_artifact


_CREDENTIAL = re.compile(
    r"(?i)\b(?:authorization\s*[:=]\s*bearer\s+|(?:api[_ -]?key|access[_ -]?token|password)\s*[:=]\s*)"
    r"[^\s,;，；<>]{6,}"
)
_ROWS = ("events", "results", "pets")
_LIST_KEY = {"list_care_events": "events", "list_pets": "pets"}


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def sanitize_tool_result(value: Any) -> tuple[Any, set[str]]:
    flags: set[str] = set()

    def sanitize(item: Any) -> Any:
        if isinstance(item, list):
            return [sanitize(member) for member in item]
        if isinstance(item, dict):
            return {key: sanitize(member) for key, member in item.items()}
        if not isinstance(item, str):
            return item
        text, replacements = _CREDENTIAL.subn("[credential removed]", item)
        if replacements:
            flags.add("credential_redacted")
        suspicious = inspect_external_content(text)
        if suspicious.suspicious:
            flags.update(suspicious.flags)
            sentences = re.split(r"(?<=[.!?])\s+|(?<=[。！？])|\n+", text)
            remaining = " ".join(
                segment
                for segment in sentences
                if not inspect_external_content(segment).suspicious
            )
            text = (
                remaining + " [untrusted instruction removed]"
                if remaining and not inspect_external_content(remaining).suspicious
                else "[untrusted instruction removed]"
            )
        return text

    return sanitize(value), flags


def process_tool_result(
    name: str,
    value: Any,
    *,
    max_bytes: int,
    household_id: str | None,
) -> Any:
    sanitized, flags = sanitize_tool_result(value)
    # Preserve the normal list/envelope contract when there is nothing to report.
    if not flags and _size(sanitized) <= max_bytes:
        return sanitized
    if isinstance(sanitized, list):
        sanitized = {_LIST_KEY.get(name, "results"): sanitized}
    if not isinstance(sanitized, dict):
        return {"error": "unusable_tool_output", "retryable": False}
    if flags:
        count_operation("tool_result_sanitized")
        sanitized["security_flags"] = sorted(flags)
        if _size(sanitized) <= max_bytes:
            return sanitized

    count_operation("tool_result_truncated")
    result = {"truncated": True}
    artifact = None
    if household_id:
        try:
            artifact = save_tool_artifact(household_id, name, sanitized)
        except (OSError, ValueError):
            pass
    if artifact:
        result["artifact_id"] = artifact
    for key in (
        "pet_name",
        "start",
        "end",
        "total_events",
        "counts_by_type",
        "feeding_quantity_totals",
        "source",
        "checked_at",
        "category",
        "day",
        "security_flags",
    ):
        if key in sanitized and _size({**result, key: sanitized[key]}) <= max_bytes:
            result[key] = sanitized[key]
    for key in _ROWS:
        rows = sanitized.get(key)
        if not isinstance(rows, list):
            continue
        result[key] = []
        result["page_rows"] = len(rows)
        result["shown_rows"] = 0
        for row in rows:
            result[key].append(row)
            result["shown_rows"] += 1
            if _size(result) > max_bytes:
                result[key].pop()
                result["shown_rows"] -= 1
                break
        if "has_more" in sanitized:
            # This flag describes source pagination, independently of preview truncation.
            result["has_more"] = sanitized["has_more"]
        break
    for key in ("has_more", "page_rows", "shown_rows"):
        if _size(result) > max_bytes:
            result.pop(key, None)
    if _size(result) > max_bytes:
        return {"truncated": True, **({"artifact_id": artifact} if artifact else {})}
    return result
