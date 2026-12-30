"""Safe, structured feedback for model-proposed tool calls."""

import json
import re
from itertools import islice
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry


_STATUS = ("ok", "empty", "error", "unknown")


def tool_outcome(observation: Any) -> dict[str, Any]:
    """Extract execution metadata without copying arguments or result text."""
    if not isinstance(observation, dict) or observation.get("status") not in _STATUS:
        return {"status": "unknown"}
    outcome = {"status": observation["status"]}
    if outcome["status"] == "error":
        error = observation.get("error")
        if isinstance(error, dict):
            code = error.get("error")
            if isinstance(code, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", code):
                outcome["error_code"] = code
            if isinstance(error.get("retryable"), bool):
                outcome["retryable"] = error["retryable"]
    data = observation.get("data")
    if isinstance(data, dict):
        artifact = data.get("artifact_id")
        if isinstance(artifact, str) and re.fullmatch(r"[0-9a-f]{32}", artifact):
            outcome["artifact_id"] = artifact
    return outcome


def tool_feedback_observation(content: Any) -> dict[str, Any]:
    try:
        value = json.loads(content)
    except (TypeError, ValueError):
        return {"status": "unknown"}
    if isinstance(value, dict) and value.get("status") in _STATUS:
        return value
    return json.loads(observation_content(value))


def observation_content(output: Any) -> str:
    if isinstance(output, dict) and isinstance(output.get("error"), str):
        error = {
            key: output[key]
            for key in ("error", "fields", "retryable")
            if key in output
        }
        return json.dumps({"status": "error", "error": error}, ensure_ascii=False)
    empty = (
        output is None
        or output == []
        or (
            isinstance(output, dict)
            and not (output.get("truncated") is True and output.get("page_rows"))
            and any(output.get(key) == [] for key in ("results", "events", "pets"))
        )
    )
    return json.dumps(
        {"status": "empty" if empty else "ok", "data": output},
        ensure_ascii=False,
    )


def argument_errors(arguments: dict, schema: dict) -> list[dict[str, str]]:
    validator = Draft202012Validator(
        schema, registry=Registry(), format_checker=FormatChecker()
    )
    return [
        {
            "field": ".".join(map(str, error.absolute_path))[:120] or "$",
            "rule": str(error.validator)[:60],
            **(
                {
                    "required": next(
                        name
                        for name in error.validator_value
                        if name not in error.instance
                    )
                }
                if error.validator == "required"
                else {}
            ),
        }
        for error in islice(validator.iter_errors(arguments), 4)
    ]
