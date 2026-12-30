"""Application-owned projections for the data allowed out of read tools."""

import json
from typing import Any


def _pick(value: Any, fields: str) -> dict | None:
    if not isinstance(value, dict):
        return None
    # Scalar fields may not carry arbitrary nested objects.
    return {
        field: value[field]
        for field in fields.split()
        if field in value
        and (value[field] is None or isinstance(value[field], (str, bool, int, float)))
    }


def _rows(value: Any, fields: str) -> list[dict]:
    if not isinstance(value, list):
        return []
    return [projected for row in value if (projected := _pick(row, fields))]


_PETS = "id pet_id name pet_name species created_at"
_RECORDS = "id pet_id pet_name event_type occurred_at description quantity created_at"
_PASSAGES = "chunk_id citation source_id source_url source_type trust_level verified_at topic species score text title"
_PLACES = "poi_id name address phone hours today_hours distance_m requested_day_reported_open requested_day_status service_evidence url"
_WEEKDAYS = "monday tuesday wednesday thursday friday saturday sunday"
_EVENT_TYPES = "feeding medication symptom weight appointment other"
_UNITS = "g ml pouch can tablet capsule scoop kg"
_READ_NAMES = {
    "list_pets",
    "list_care_events",
    "summarize_care_events",
    "search_knowledge",
    "get_knowledge_source",
    "search_vet_clinics",
}


def project_tool_value(name: str, value: Any) -> Any:
    if name not in _READ_NAMES:
        return value
    if isinstance(value, dict) and "error" in value:
        return {"error": "tool_execution_failed", "retryable": False}
    if name == "list_pets":
        if isinstance(value, list):
            return _rows(value, _PETS)
        if isinstance(value, dict) and isinstance(value.get("pets"), list):
            return {"pets": _rows(value["pets"], _PETS)}
    if name == "list_care_events" and isinstance(value, list):
        return _rows(value, _RECORDS)
    if name in {"list_care_events", "summarize_care_events"} and isinstance(
        value, dict
    ):
        result = (
            _pick(
                value,
                "pet_name start end total_events has_more truncated manifest_sha256",
            )
            or {}
        )
        if isinstance(value.get("events"), list):
            result["events"] = _rows(value["events"], _RECORDS)
        for key, fields in (
            ("counts_by_type", _EVENT_TYPES),
            ("feeding_quantity_totals", _UNITS),
        ):
            if (part := _pick(value.get(key), fields)) is not None:
                result[key] = part
        if isinstance(value.get("feeding_quantity_evidence"), dict):
            result["feeding_quantity_evidence"] = {
                unit: [item for item in ids if isinstance(item, str)]
                for unit, ids in value["feeding_quantity_evidence"].items()
                if unit in _UNITS.split() and isinstance(ids, list)
            }
        weight = value.get("weight_summary")
        if (
            facts := _pick(weight, "first_kg last_kg change_kg min_kg max_kg trend")
        ) is not None:
            facts["measurements"] = _rows(
                weight.get("measurements"), "event_id occurred_at kg"
            )
            result["weight_summary"] = facts
        elif "weight_summary" in value:
            result["weight_summary"] = None
        return result
    if name in {
        "search_knowledge",
        "get_knowledge_source",
        "search_vet_clinics",
    } and isinstance(value, dict):
        result = (
            _pick(
                value,
                "source checked_at today_weekday day category species truncated is_live",
            )
            or {}
        )
        raw_rows = value.get("results")
        if isinstance(raw_rows, list):
            rows = []
            for row in raw_rows:
                fields = _PLACES if name == "search_vet_clinics" else _PASSAGES
                if not (item := _pick(row, fields)):
                    continue
                if name == "search_vet_clinics":
                    for key, allow in (
                        ("weekly_hours", _WEEKDAYS),
                        ("field_sources", _PLACES),
                    ):
                        if isinstance(row.get(key), dict):
                            item[key] = _pick(row[key], allow) or {}
                elif isinstance(row.get("heading_path"), list):
                    item["heading_path"] = [
                        part for part in row["heading_path"] if isinstance(part, str)
                    ]
                if name != "search_vet_clinics" and isinstance(
                    row.get("chunk_metadata"), dict
                ):
                    meta = _pick(
                        row["chunk_metadata"],
                        "ordinal parent_id start_offset end_offset page extraction_method "
                        "document_sha256 strategy max_chars overlap_chars search_token_count "
                        "section_start section_end previous_chunk_id next_chunk_id "
                        "excerpt_start_offset excerpt_end_offset",
                    )
                    item["chunk_metadata"] = {
                        key: value
                        for key, value in (meta or {}).items()
                        if value is None or type(value) in (str, int)
                    }
                rows.append(item)
            result["results"] = rows
        return result
    return {"error": "invalid_tool_output", "retryable": False}


def project_mcp_reply(name: str, reply: dict) -> dict:
    """Rebuild the public bridge payload so the text mirror cannot leak raw fields."""
    if name not in _READ_NAMES:
        return reply
    if reply.get("isError"):
        return {
            "isError": True,
            "content": [{"type": "text", "text": "MCP tool execution failed."}],
        }
    structured = reply.get("structuredContent")
    wrapped = isinstance(structured, dict) and "result" in structured
    value = structured["result"] if wrapped else structured
    if structured is None:
        text = [
            entry["text"]
            for entry in reply.get("content", [])
            if isinstance(entry, dict)
            and entry.get("type") == "text"
            and isinstance(entry.get("text"), str)
        ]
        if len(text) == 1:
            try:
                value = json.loads(text[0])
            except ValueError:
                pass
    projected = project_tool_value(name, value)
    if isinstance(projected, dict) and "error" in projected:
        return {
            "isError": True,
            "content": [{"type": "text", "text": "MCP tool returned invalid data."}],
        }
    public = {"result": projected} if wrapped else projected
    return {
        "structuredContent": public,
        "content": [{"type": "text", "text": json.dumps(public, ensure_ascii=False)}],
        "isError": False,
    }
