import asyncio
import os
import unittest
from unittest.mock import patch

from backend.app.agent.run_budget import bound_request
from backend.app.core.resilience import AsyncCircuitBreaker
from backend.app.services.mcp_client import (
    MCPClientError,
    MCPRequestSession,
    MCPToolClient,
)


class ManagedMCPEnvironmentTests(unittest.TestCase):
    def test_managed_child_receives_only_its_own_credentials_and_required_configuration(
        self,
    ):
        with patch.dict(
            os.environ,
            {
                "PETCARE_HOUSEHOLDS_JSON": "other-client-credentials",
                "PETCARE_SMTP_PASSWORD": "smtp-secret",
                "PETCARE_GOOGLE_CALENDAR_REFRESH_TOKEN": "calendar-secret",
                "MODEL_API_KEY": "embedding-secret",
                "KNOWLEDGE_RETRIEVER": "bm25",
                "PETCARE_DATABASE_BACKEND": "sqlite",
            },
            clear=True,
        ):
            env = MCPToolClient._server_parameters("caller-key", read_only=True).env
            assert env == {
                "PETCARE_DATABASE_BACKEND": "sqlite",
                "KNOWLEDGE_RETRIEVER": "bm25",
                "PETCARE_MCP_API_KEY": "caller-key",
                "PETCARE_MCP_MANAGED": "1",
                "PETCARE_MCP_READ_ONLY": "1",
            }
            with patch.dict(os.environ, {"KNOWLEDGE_RETRIEVER": "hybrid"}):
                assert (
                    MCPToolClient._server_parameters("caller-key").env["MODEL_API_KEY"]
                    == "embedding-secret"
                )


class FakeTool:
    def __init__(self, name: str) -> None:
        self.name = name

    def model_dump(self, **kwargs):
        del kwargs
        return {"name": self.name}


class FakeResult:
    def model_dump(self, **kwargs):
        del kwargs
        return {"isError": False, "structuredContent": {"result": []}}


class FakeSession:
    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.calls = 0

    async def call_tool(self, name, arguments):
        del name, arguments
        self.calls += 1
        if self.calls <= self.failures:
            raise ConnectionError("transient")
        return FakeResult()


class MCPRequestSessionTests(unittest.TestCase):
    @staticmethod
    def _bound(
        session: FakeSession, *, attempts: int = 2, breaker_threshold: int = 5
    ) -> MCPRequestSession:
        return MCPRequestSession(
            api_key="household-key",
            session=session,
            tools=[FakeTool("list_pets"), FakeTool("confirm_care_event")],
            allowed_tools={"list_pets", "confirm_care_event"},
            read_only_tools={"list_pets"},
            read_retry_attempts=attempts,
            circuit_breaker=AsyncCircuitBreaker(failure_threshold=breaker_threshold),
        )

    def test_read_tool_retries_once_inside_request_session(self) -> None:
        session = FakeSession(failures=1)

        result = asyncio.run(
            self._bound(session).call_tool(
                api_key="household-key", name="list_pets", arguments={}
            )
        )

        self.assertFalse(result["isError"])
        self.assertEqual(session.calls, 2)

    def test_fourth_read_attempt_requires_configuration_and_remaining_budget(self):
        class Request:
            run_timeout_seconds = 5
            max_request_model_calls = 1
            max_request_model_tokens = 100
            max_request_tool_calls = 1

            def __init__(self, limit):
                self.max_request_mcp_attempts = limit

            @bound_request
            async def run(self, bound):
                return await bound.call_tool(
                    api_key="household-key",
                    name="list_pets",
                    arguments={},
                )

        for configured, budget, threshold, expected in (
            (3, 4, 5, 3),
            (4, 3, 5, 3),
            (4, 4, 3, 3),
            (4, 4, 5, 4),
        ):
            with self.subTest(configured=configured, budget=budget, breaker=threshold):
                session = FakeSession(failures=3)
                operation = Request(budget).run(
                    self._bound(
                        session, attempts=configured, breaker_threshold=threshold
                    )
                )
                if expected == 3:
                    with self.assertRaises(MCPClientError):
                        asyncio.run(operation)
                else:
                    self.assertFalse(asyncio.run(operation)["isError"])
                self.assertEqual(session.calls, expected)

    def test_write_tool_is_never_automatically_retried(self) -> None:
        session = FakeSession(failures=1)

        with self.assertRaises(MCPClientError):
            asyncio.run(
                self._bound(session).call_tool(
                    api_key="household-key",
                    name="confirm_care_event",
                    arguments={},
                )
            )

        self.assertEqual(session.calls, 1)


if __name__ == "__main__":
    unittest.main()
