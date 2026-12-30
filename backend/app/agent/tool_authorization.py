"""Deterministic task-scope authorization between model output and tools."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ToolSecurityMetadata:
    permission: str
    side_effect: bool = False
    requires_confirmation: bool = False
    external_transfer: bool = False


@dataclass(frozen=True)
class TaskScope:
    allowed_tools: frozenset[str]
    granted_permissions: frozenset[str]
    allow_side_effects: bool = False
    allow_external_transfer: bool = False
    confirmed_operation_id: str | None = None


TOOL_SECURITY: dict[str, ToolSecurityMetadata] = {
    "list_pets": ToolSecurityMetadata("pet:read"),
    "list_care_events": ToolSecurityMetadata("care:read"),
    "summarize_care_events": ToolSecurityMetadata("care:read"),
    "search_knowledge": ToolSecurityMetadata("knowledge:read"),
    "get_knowledge_source": ToolSecurityMetadata("knowledge:read"),
    "search_vet_clinics": ToolSecurityMetadata("map:read"),
    "prepare_care_event": ToolSecurityMetadata("care:write", side_effect=True),
    "confirm_care_event": ToolSecurityMetadata(
        "care:write", side_effect=True, requires_confirmation=True
    ),
    "cancel_care_event": ToolSecurityMetadata(
        "care:write", side_effect=True, requires_confirmation=True
    ),
    "send_summary_email": ToolSecurityMetadata(
        "email:send",
        side_effect=True,
        requires_confirmation=True,
        external_transfer=True,
    ),
}


class ToolAuthorizationError(PermissionError):
    pass


def authorize_tool_call(name: str, scope: TaskScope) -> None:
    metadata = TOOL_SECURITY.get(name)
    if metadata is None:
        raise ToolAuthorizationError("DENY_UNKNOWN_TOOL")
    if name not in scope.allowed_tools:
        raise ToolAuthorizationError("DENY_TASK_SCOPE")
    if metadata.permission not in scope.granted_permissions:
        raise ToolAuthorizationError("DENY_PERMISSION")
    if metadata.side_effect and not scope.allow_side_effects:
        raise ToolAuthorizationError("DENY_SIDE_EFFECT")
    if metadata.external_transfer and not scope.allow_external_transfer:
        raise ToolAuthorizationError("DENY_EXTERNAL_TRANSFER")
    if metadata.requires_confirmation and not scope.confirmed_operation_id:
        raise ToolAuthorizationError("DENY_CONFIRMATION_REQUIRED")
