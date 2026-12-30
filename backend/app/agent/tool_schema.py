"""Compile model-facing schemas without changing execution-time constraints."""

from typing import Any

from jsonschema import Draft202012Validator, SchemaError


class ToolSchemaError(ValueError):
    """The tool cannot be safely represented in the current model menu."""


def function_tool(tool: dict[str, Any], *, dialect: str) -> dict[str, Any]:
    original = tool.get("inputSchema")
    if not isinstance(original, dict):
        raise ToolSchemaError("Tool inputSchema must be an object.")
    try:
        Draft202012Validator.check_schema(original)
    except SchemaError as exc:
        raise ToolSchemaError("Invalid tool input schema.") from exc

    remaining = 4096

    def expand(value, active=()):
        nonlocal remaining
        remaining -= 1
        if remaining < 0 or len(active) > 32:
            raise ToolSchemaError("Tool schema exceeds the expansion limit.")
        if isinstance(value, list):
            return [expand(item, active) for item in value]
        if not isinstance(value, dict):
            return value
        if "$dynamicRef" in value or "$recursiveRef" in value:
            raise ToolSchemaError("Dynamic schema references are unsupported.")
        if "$id" in value and value is not original:
            raise ToolSchemaError("Nested schema resource identifiers are unsupported.")
        ref = value.get("$ref")
        result = {}
        for key, item in value.items():
            if key in {"$ref", "$defs", "definitions"}:
                continue
            if dialect == "gemini" and key in {"title", "examples", "$comment"}:
                continue
            if key in {
                "properties",
                "patternProperties",
                "dependentSchemas",
            } and isinstance(item, dict):
                result[key] = {
                    name: expand(schema, active) for name, schema in item.items()
                }
            elif key in {
                "additionalProperties",
                "unevaluatedProperties",
                "propertyNames",
                "items",
                "prefixItems",
                "contains",
                "unevaluatedItems",
                "allOf",
                "anyOf",
                "oneOf",
                "not",
                "if",
                "then",
                "else",
            }:
                result[key] = expand(item, active)
            else:
                result[key] = item
        if ref is None:
            return result
        if not isinstance(ref, str) or not ref.startswith("#/") or ref in active:
            raise ToolSchemaError(
                "Only nonrecursive local schema references are supported."
            )
        target = original
        try:
            for token in ref[2:].split("/"):
                target = target[token.replace("~1", "/").replace("~0", "~")]
        except (KeyError, TypeError) as exc:
            raise ToolSchemaError(
                "Tool schema reference could not be resolved."
            ) from exc
        expanded = expand(target, (*active, ref))
        return {"allOf": [expanded, result]} if result else expanded

    schema = expand(original)
    if original.get("type") != "object" and not isinstance(original.get("$ref"), str):
        raise ToolSchemaError("Tool input must declare named object arguments.")
    if not isinstance(schema, dict):
        raise ToolSchemaError("Tool input must resolve to an object schema.")
    return {
        "type": "function",
        "function": {
            "name": tool["name"],
            "description": tool.get("description", ""),
            "parameters": schema,
        },
    }
