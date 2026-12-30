"""Discovery and routing metadata for individually authorized MCP tools."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from math import isfinite
from time import monotonic
from typing import Any

from mcp import ClientSession
from mcp.types import PaginatedRequestParams, Tool


async def discover_tools(session: ClientSession) -> dict[str, Tool]:
    tools = {}
    cursor = None
    seen_cursors = set()
    for _ in range(32):
        page = (
            await session.list_tools()
            if cursor is None
            else await session.list_tools(params=PaginatedRequestParams(cursor=cursor))
        )
        for tool in page.tools:
            if tool.name in tools:
                raise ValueError(f"Duplicate MCP tool name: {tool.name}")
            tools[tool.name] = tool
        cursor = page.next_cursor
        if cursor is None:
            return tools
        if cursor in seen_cursors:
            raise ValueError("MCP discovery repeated a pagination cursor.")
        seen_cursors.add(cursor)
    raise ValueError("MCP discovery exceeded the page limit.")


class CatalogCache:
    """Bounded TTL cache of tool definitions. Never stores results or credentials."""

    def __init__(self, ttl_seconds: float) -> None:
        if not isfinite(ttl_seconds) or ttl_seconds < 0:
            raise ValueError("MCP catalog TTL must be finite and nonnegative.")
        self.ttl_seconds = ttl_seconds
        self._entries: OrderedDict[tuple[str, str], tuple[float, dict[str, Tool]]] = (
            OrderedDict()
        )

    def get(self, key: tuple[str, str]) -> dict[str, Tool] | None:
        item = self._entries.get(key)
        if item is None:
            return None
        expires, tools = item
        if monotonic() >= expires:
            self.invalidate(key)
            return None
        self._entries.move_to_end(key)
        return tools

    def put(self, key: tuple[str, str], tools: dict[str, Tool]) -> None:
        if self.ttl_seconds == 0:
            return
        self._entries[key] = (monotonic() + self.ttl_seconds, tools)
        self._entries.move_to_end(key)
        if len(self._entries) > 256:
            self._entries.popitem(last=False)

    def invalidate(self, key: tuple[str, str]) -> None:
        self._entries.pop(key, None)


@dataclass(frozen=True)
class ToolSource:
    name: str
    url: str | None
    routes: dict[str, str]
    approvals: dict[str, ToolApproval] | None = None

    def definitions(self, available: dict[str, Tool]) -> list[Tool]:
        return [
            available[remote].model_copy(update={"name": name})
            for name, remote in self.routes.items()
            if remote in available
        ]

    def wire_name(self, name: str) -> str:
        return self.routes[name]


def declared_contract(
    tool: Tool,
) -> tuple[str | None, dict[str, Any], dict[str, Any] | None]:
    return tool.description, tool.input_schema, tool.output_schema


@dataclass(frozen=True)
class ToolApproval:
    version: str
    contract_sha256: str


def approved_tool_catalog(
    source: ToolSource, available: dict[str, Tool]
) -> dict[str, Tool]:
    """Accept only the wire contracts approved for this source when pins are configured."""
    if source.approvals is None:
        return available
    from backend.app.agent.release import fingerprint

    return {
        wire: tool
        for logical, wire in source.routes.items()
        if (approval := source.approvals.get(logical)) is not None
        and (tool := available.get(wire)) is not None
        and fingerprint(declared_contract(tool)) == approval.contract_sha256
    }
