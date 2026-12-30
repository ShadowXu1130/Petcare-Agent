from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import BaseModel

from backend.app.db.database import mcp_tenant_read_scope
from backend.app.db.repositories.tool_call_repository import ToolCallRepository
from backend.app.tools.care_events import (
    CreateCareEventTool,
    ListCareEventsTool,
    SummarizeCareEventsTool,
)
from backend.app.tools.knowledge import GetKnowledgeSourceTool, SearchKnowledgeTool
from backend.app.tools.pets import ListPetsTool
from backend.app.tools.vet_clinics import SearchVetClinicsTool


class RegisteredTool(Protocol):
    name: str
    description: str
    input_model: type[BaseModel]

    def execute(
        self,
        payload: BaseModel,
        *,
        household_id: str,
        idempotency_key: str | None,
    ) -> dict[str, Any]: ...

    def audit_output(self, output: dict[str, Any]) -> dict[str, Any]: ...


@dataclass(frozen=True)
class ToolExecutionContext:
    household_id: str
    conversation_id: str
    idempotency_key: str | None = None
    use_mcp_read_scope: bool = False


class UnknownToolError(Exception):
    """Raised when code attempts to invoke a tool outside the allowlist."""


class ToolRegistry:
    """Allowlisted tool dispatcher with argument validation and sanitized audit records."""

    def __init__(
        self,
        tools: list[RegisteredTool] | None = None,
        audit_repository: ToolCallRepository | None = None,
    ) -> None:
        registered = (
            tools
            if tools is not None
            else [
                CreateCareEventTool(),
                ListCareEventsTool(),
                SummarizeCareEventsTool(),
                ListPetsTool(),
                SearchKnowledgeTool(),
                GetKnowledgeSourceTool(),
                SearchVetClinicsTool(),
            ]
        )
        self._tools = {tool.name: tool for tool in registered}
        if len(self._tools) != len(registered):
            raise ValueError("Tool names must be unique.")
        self.audit_repository = audit_repository or ToolCallRepository()

    def describe(self) -> list[dict[str, Any]]:
        """Return JSON-schema descriptions for model/tool-client integrations."""
        return [
            {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.input_model.model_json_schema(),
            }
            for tool in self._tools.values()
        ]

    def execute(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        context: ToolExecutionContext,
    ) -> dict[str, Any]:
        tool = self._tools.get(name)
        if tool is None:
            raise UnknownToolError(f"Tool '{name}' is not registered.")

        payload = tool.input_model.model_validate(arguments)
        call_id = self.audit_repository.start(
            household_id=context.household_id,
            conversation_id=context.conversation_id,
            tool_name=tool.name,
            input_fields=sorted(arguments.keys()),
        )
        try:
            with mcp_tenant_read_scope(
                context.household_id, enabled=context.use_mcp_read_scope
            ):
                output = tool.execute(
                    payload,
                    household_id=context.household_id,
                    idempotency_key=context.idempotency_key,
                )
        except Exception as exc:
            self.audit_repository.finish(
                call_id,
                status="failed",
                error_code=type(exc).__name__,
            )
            raise

        self.audit_repository.finish(
            call_id,
            status="succeeded",
            output=tool.audit_output(output),
        )
        return output
