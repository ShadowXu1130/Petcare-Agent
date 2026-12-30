from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from backend.app.agent.tool_authorization import (
    TOOL_SECURITY,
    TaskScope,
    ToolAuthorizationError,
    authorize_tool_call,
)
from backend.app.agent.tool_projection import project_mcp_reply
from backend.app.core.security import get_household_id
from backend.app.services.mcp_client import MCPClientError, MCPToolClient

router = APIRouter()
client = MCPToolClient()
BRIDGE_TOOLS = frozenset(MCPToolClient.READ_ONLY_TOOLS | {"prepare_care_event"})


class MCPToolCallRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    arguments: dict[str, Any] = Field(default_factory=dict)


@router.get("/tools")
async def list_mcp_tools(
    request: Request,
    _: str = Depends(get_household_id),
) -> dict[str, Any]:
    """Discover tools from the local MCP server through the Python MCP client."""
    try:
        result = await client.list_tools(api_key=request.headers["x-api-key"])
        return {
            "tools": [tool for tool in result["tools"] if tool["name"] in BRIDGE_TOOLS]
        }
    except MCPClientError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc


@router.post("/tools/call")
async def call_mcp_tool(
    payload: MCPToolCallRequest,
    request: Request,
    _: str = Depends(get_household_id),
) -> dict[str, Any]:
    """Call an allowlisted MCP tool after validating the caller's household API key."""
    if payload.name in {"confirm_care_event", "cancel_care_event"}:
        raise HTTPException(
            status_code=403,
            detail="Use the explicit Agent action approval or rejection endpoint.",
        )
    try:
        authorize_tool_call(
            payload.name,
            TaskScope(
                allowed_tools=BRIDGE_TOOLS,
                granted_permissions=frozenset(
                    TOOL_SECURITY[name].permission for name in BRIDGE_TOOLS
                ),
                allow_side_effects=payload.name == "prepare_care_event",
            ),
        )
        result = await client.call_tool(
            api_key=request.headers["x-api-key"],
            name=payload.name,
            arguments=payload.arguments,
        )
        return project_mcp_reply(payload.name, result)
    except (ValueError, ToolAuthorizationError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except MCPClientError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
