"""Conservative, directional compatibility checks for MCP tool schemas."""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class Change:
    path: str
    severity: Literal["compatible", "breaking", "review"]
    reason: str


_DISPLAY_FIELDS = {"title", "description", "$comment", "examples"}
_SHAPE_FIELDS = {
    "properties",
    "required",
    "enum",
    "minimum",
    "maximum",
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
    "additionalProperties",
}
_LOWER = {"minimum", "minLength", "minItems"}
_UPPER = {"maximum", "maxLength", "maxItems"}


def _validation_shape(schema):
    """Ignore display annotations at schema nodes while preserving literal values."""
    if not isinstance(schema, dict):
        return schema
    shape = {key: value for key, value in schema.items() if key not in _DISPLAY_FIELDS}
    for key in (
        "$defs",
        "definitions",
        "properties",
        "patternProperties",
        "dependentSchemas",
    ):
        if isinstance(children := shape.get(key), dict):
            shape[key] = {
                name: _validation_shape(child) for name, child in children.items()
            }
    for key in ("anyOf", "allOf", "oneOf", "prefixItems"):
        if isinstance(children := shape.get(key), list):
            shape[key] = [_validation_shape(child) for child in children]
    for key in (
        "items",
        "additionalProperties",
        "contains",
        "not",
        "if",
        "then",
        "else",
    ):
        if isinstance(child := shape.get(key), dict):
            shape[key] = _validation_shape(child)
    return shape


def compare_schema(
    old: dict, new: dict, *, output: bool = False, path: str = "$"
) -> list[Change]:
    """Existing inputs must still be accepted; new outputs must fit old consumers.

    Nontrivial features and ambiguous interactions are reported for review rather
    than claimed compatible.
    """
    old, new = _validation_shape(old), _validation_shape(new)
    changes = []
    for key in sorted((old.keys() | new.keys()) - _DISPLAY_FIELDS - _SHAPE_FIELDS):
        if old.get(key) != new.get(key):
            changes.append(
                Change(
                    f"{path}.{key}",
                    "breaking" if key in {"type", "const"} else "review",
                    "Schema assertion changed.",
                )
            )
    old_properties, new_properties = (
        old.get("properties", {}),
        new.get("properties", {}),
    )
    old_required, new_required = (
        set(old.get("required", [])),
        set(new.get("required", [])),
    )
    for name in sorted(new_required - old_required):
        changes.append(
            Change(
                f"{path}.{name}",
                "compatible" if output else "breaking",
                "Field became required.",
            )
        )
    for name in sorted(old_required - new_required):
        changes.append(
            Change(
                f"{path}.{name}",
                "breaking" if output else "compatible",
                "Field became optional.",
            )
        )
    for name in sorted(old_properties.keys() - new_properties.keys()):
        if name in old_required - new_required and output:
            continue
        changes.append(
            Change(
                f"{path}.{name}",
                "review" if output else "breaking",
                "Declared field removed.",
            )
        )
    for name in sorted(new_properties.keys() - old_properties.keys()):
        if output:
            severity = (
                "compatible"
                if old.get("additionalProperties", True) is True
                else "breaking"
            )
        elif name in new_required:
            continue
        elif old.get("additionalProperties", True) is False:
            severity = "compatible"
        else:
            # A formerly unrestricted extra field may now be constrained.
            severity = "review"
        changes.append(Change(f"{path}.{name}", severity, "Declared field added."))
    for name in sorted(old_properties.keys() & new_properties.keys()):
        before, after = old_properties[name], new_properties[name]
        if isinstance(before, dict) and isinstance(after, dict):
            changes.extend(
                compare_schema(before, after, output=output, path=f"{path}.{name}")
            )
        elif before != after:
            changes.append(
                Change(f"{path}.{name}", "review", "Boolean field schema changed.")
            )
    for key in sorted(_LOWER | _UPPER):
        before = old.get(key, float("-inf") if key in _LOWER else float("inf"))
        after = new.get(key, float("-inf") if key in _LOWER else float("inf"))
        if before == after:
            continue
        tightened = after > before if key in _LOWER else after < before
        changes.append(
            Change(
                f"{path}.{key}",
                "compatible" if tightened == output else "breaking",
                "Constraint boundary changed.",
            )
        )
    if old.get("enum") != new.get("enum"):
        before = old.get("enum")
        after = new.get("enum")
        wider = after is None or (
            before is not None and all(item in after for item in before)
        )
        narrower = before is None or (
            after is not None and all(item in before for item in after)
        )
        changes.append(
            Change(
                f"{path}.enum",
                "compatible" if (narrower if output else wider) else "breaking",
                "Allowed values changed.",
            )
        )
    before, after = (
        old.get("additionalProperties", True),
        new.get("additionalProperties", True),
    )
    if before != after:
        severity = "review"
        if isinstance(before, bool) and isinstance(after, bool):
            severity = "compatible" if before == output else "breaking"
        changes.append(
            Change(
                f"{path}.additionalProperties", severity, "Extra-field policy changed."
            )
        )
    return changes


def compare_contracts(before: dict, after: dict) -> list[Change]:
    changes = []
    for name in sorted(before.keys() - after.keys()):
        changes.append(Change(name, "breaking", "Tool removed."))
    for name in sorted(after.keys() - before.keys()):
        changes.append(Change(name, "compatible", "Tool added."))
    for name in sorted(before.keys() & after.keys()):
        for key in ("inputSchema", "outputSchema"):
            old, new = before[name].get(key), after[name].get(key)
            if old == new:
                continue
            if isinstance(old, dict) and isinstance(new, dict):
                changes.extend(
                    compare_schema(
                        old, new, output=key == "outputSchema", path=f"{name}.{key}"
                    )
                )
            else:
                changes.append(
                    Change(f"{name}.{key}", "review", "Schema presence changed.")
                )
    return changes
