import os
import unittest
from contextlib import asynccontextmanager
from unittest.mock import patch

from mcp import types

from backend.app.services.mcp_catalog import CatalogCache, discover_tools
from backend.app.services.mcp_client import MCPClientError, MCPToolClient


def tool(name):
    return types.Tool(name=name, input_schema={"type": "object"})


class CatalogTests(unittest.IsolatedAsyncioTestCase):
    async def test_discovers_all_pages_and_rejects_repeated_cursor(self):
        class Paginated:
            def __init__(self, repeats):
                self.repeats = repeats
                self.cursors = []

            async def list_tools(self, *, params=None):
                cursor = params.cursor if params else None
                self.cursors.append(cursor)
                if cursor is None:
                    return types.ListToolsResult(tools=[tool("first")], next_cursor="2")
                return types.ListToolsResult(
                    tools=[tool("second")], next_cursor="2" if self.repeats else None
                )

        server = Paginated(False)
        self.assertEqual(set(await discover_tools(server)), {"first", "second"})
        self.assertEqual(server.cursors, [None, "2"])
        with self.assertRaisesRegex(ValueError, "repeated"):
            await discover_tools(Paginated(True))

    async def test_tool_list_notification_invalidates_catalog_and_blocks_old_schema(
        self,
    ):
        class Session:
            def __init__(self, *_args, message_handler, **_kwargs):
                self.notify = message_handler
                self.maximum = 20
                self.invocations = 0

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                pass

            async def initialize(self):
                return None

            async def list_tools(self):
                return types.ListToolsResult(
                    tools=[
                        types.Tool(
                            name="list_pets",
                            input_schema={
                                "type": "object",
                                "properties": {
                                    "limit": {
                                        "type": "integer",
                                        "maximum": self.maximum,
                                    }
                                },
                            },
                        )
                    ]
                )

            async def call_tool(self, *_args):
                self.invocations += 1
                return types.CallToolResult(
                    content=[], structured_content={"result": []}
                )

        @asynccontextmanager
        async def transport(*_args, **_kwargs):
            yield None, None

        sessions = []

        def session_factory(*args, **kwargs):
            session = Session(*args, **kwargs)
            sessions.append(session)
            return session

        with (
            patch.dict(
                os.environ,
                {
                    "PETCARE_MCP_HTTP_URL": "http://127.0.0.1:8000/mcp",
                    "PETCARE_MCP_SERVERS_JSON": "{}",
                },
            ),
            patch("backend.app.services.mcp_client.streamable_http_client", transport),
            patch(
                "backend.app.services.mcp_client.ClientSession",
                side_effect=session_factory,
            ),
        ):
            client = MCPToolClient()
            async with client.request_session(api_key="fixture") as active:
                original = await active.list_tools(api_key="fixture")
                live = sessions[0]
                live.maximum = 10
                await live.notify(types.ToolListChangedNotification())
                with self.assertRaisesRegex(MCPClientError, "contract changed"):
                    await active.call_tool(
                        api_key="fixture", name="list_pets", arguments={"limit": 20}
                    )
                self.assertEqual(live.invocations, 0)
            async with client.request_session(api_key="fixture") as next_request:
                refreshed = await next_request.list_tools(api_key="fixture")
                self.assertNotEqual(
                    original["catalog_version"], refreshed["catalog_version"]
                )
                self.assertEqual(
                    refreshed["tools"][0]["inputSchema"]["properties"]["limit"][
                        "maximum"
                    ],
                    10,
                )

    def test_sessions_use_separate_catalog_keys_and_expire(self):
        cache = CatalogCache(10)
        with patch(
            "backend.app.services.mcp_catalog.monotonic", side_effect=[0, 1, 11]
        ):
            cache.put(("server-a", "household-a"), {"one": tool("one")})
            self.assertIsNone(cache.get(("server-a", "household-b")))
            self.assertIn("one", cache.get(("server-a", "household-a")))
            self.assertIsNone(cache.get(("server-a", "household-a")))
        cache.put(("server-b", "household-a"), {})
        cache.invalidate(("server-b", "household-a"))
        self.assertIsNone(cache.get(("server-b", "household-a")))
