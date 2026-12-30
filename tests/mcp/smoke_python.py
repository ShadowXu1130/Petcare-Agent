"""Run an installed client against the MCP server from another SDK environment."""

import asyncio
import os

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def main() -> None:
    url = os.getenv("PETCARE_MCP_TEST_URL", "http://127.0.0.1:8075/mcp")
    async with httpx2.AsyncClient(
        headers={"X-API-Key": os.environ["PETCARE_API_KEY"]},
        timeout=5,
    ) as http:
        async with streamable_http_client(url, http_client=http) as (read, write):
            async with ClientSession(read, write, read_timeout_seconds=5) as session:
                await session.initialize()
                tools = (await session.list_tools()).tools
                assert any(tool.name == "list_pets" for tool in tools)
                result = await session.call_tool("list_pets", {})
                assert not result.is_error
                assert result.structured_content == {"result": []}
    print("Python SDK interoperability smoke passed.")


if __name__ == "__main__":
    asyncio.run(main())
