import asyncio
import json
import unittest
from io import BytesIO
from unittest.mock import AsyncMock, patch

import httpx

from backend.app.agent.nodes.event_extractor import (
    ExtractionProviderError,
    OpenAICompatibleEventExtractor,
)
from backend.app.services.model_adapter import (
    ModelOutputTruncated,
    ModelTransportError,
    OpenAICompatibleModelAdapter,
    capture_stream_usage,
    parse_json_object,
    reset_stream_usage,
)


class ModelAdapterTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.adapter = OpenAICompatibleModelAdapter(
            base_url="https://fixture.test/v1",
            model="fixture",
            api_key=None,
            timeout_seconds=1,
            max_output_tokens=64,
            output_token_field="max_completion_tokens",
        )

    async def test_backup_completion_is_charged_and_stream_never_switches_after_text(
        self,
    ):
        from backend.app.services.mcp_agent import MCPToolCallingAgent

        agent = MCPToolCallingAgent(api_key="fixture")
        primary = AsyncMock()
        primary.complete.side_effect = ModelTransportError("offline")
        backup = AsyncMock()
        backup.complete.return_value = {"fixture": "backup answer"}
        agent.backup_model_adapter = backup
        messages = [
            {"role": "system", "content": "Answer clearly."},
            {"role": "user", "content": "hello"},
        ]
        with (
            patch.object(agent, "_model_transport", return_value=primary),
            patch("backend.app.services.mcp_agent.reserve_model_call") as budget,
        ):
            result = await agent._chat_completion(messages)
            self.assertEqual(result, {"fixture": "backup answer"})
            budget.assert_called_once()

            async def interrupted(_messages):
                yield "partial"
                raise ModelTransportError("connection lost")

            primary.stream = interrupted
            stream = agent._stream_chat_completion(messages)
            self.assertEqual(await anext(stream), "partial")
            with self.assertRaises(ModelTransportError):
                await anext(stream)
            backup.stream.assert_not_called()

    async def test_truncated_or_cut_off_sse_yields_no_partial_text(self):
        delta = 'data: {"choices":[{"delta":{"content":"不完整"}}]}\n\n'
        finish = 'data: {"choices":[{"delta":{},"finish_reason":"length"}]}\n\n'
        client = httpx.AsyncClient
        for tail, error in ((finish, ModelOutputTruncated), ("", ModelTransportError)):
            with self.subTest(error=error):

                def respond(request):
                    body = json.loads(request.content)
                    self.assertEqual(body["max_completion_tokens"], 64)
                    self.assertNotIn("max_tokens", body)
                    return httpx.Response(200, content=(delta + tail).encode())

                with patch(
                    "backend.app.services.model_adapter.httpx.AsyncClient",
                    side_effect=lambda **kwargs: client(
                        transport=httpx.MockTransport(respond), **kwargs
                    ),
                ):
                    stream = self.adapter.stream([{"role": "user", "content": "test"}])
                    with self.assertRaises(error):
                        await anext(stream)

    async def test_complete_sse_delivers_only_after_stop(self):
        client = httpx.AsyncClient
        events = (
            'data: {"choices":[{"delta":{"content":"已完成"}}]}\n\n'
            'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
            'data: {"choices":[],"usage":{"prompt_tokens":12,"completion_tokens":3}}\n\n'
        )
        with patch(
            "backend.app.services.model_adapter.httpx.AsyncClient",
            side_effect=lambda **kwargs: client(
                transport=httpx.MockTransport(
                    lambda _: httpx.Response(200, content=events.encode())
                ),
                **kwargs,
            ),
        ):
            usage = {}
            token = capture_stream_usage(usage)
            try:
                self.assertEqual(
                    [chunk async for chunk in self.adapter.stream([])], ["已完成"]
                )
            finally:
                reset_stream_usage(token)
            self.assertEqual(usage, {"prompt_tokens": 12, "completion_tokens": 3})

    async def test_cancelling_generation_closes_upstream_stream(self):
        reading = asyncio.Event()
        closed = asyncio.Event()
        client = httpx.AsyncClient

        class PausedStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                reading.set()
                await asyncio.Event().wait()
                yield b""

            async def aclose(self):
                closed.set()

        with patch(
            "backend.app.services.model_adapter.httpx.AsyncClient",
            side_effect=lambda **kwargs: client(
                transport=httpx.MockTransport(
                    lambda _: httpx.Response(200, stream=PausedStream())
                ),
                **kwargs,
            ),
        ):
            task = asyncio.create_task(anext(self.adapter.stream([])))
            await asyncio.wait_for(reading.wait(), timeout=1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(closed.is_set())

    def test_extractor_rejects_valid_json_with_truncation_signal(self):
        extractor = OpenAICompatibleEventExtractor(
            base_url="https://fixture.test/v1",
            model="fixture",
        )
        body = json.dumps(
            {
                "choices": [
                    {
                        "finish_reason": "length",
                        "message": {"content": '{"quantity":"两包"}'},
                    }
                ]
            }
        ).encode()
        with (
            patch(
                "backend.app.agent.nodes.event_extractor.urlopen",
                return_value=BytesIO(body),
            ),
            self.assertRaises(ExtractionProviderError),
        ):
            extractor.extract("给 DouDou 喂了半包罐头")

    def test_model_json_requires_a_single_complete_unambiguous_object(self):
        for raw in (
            '{"value":1,"value":2}',
            '{"value":NaN}',
            'text {"value":2}',
            '{"outer":{"value":2}',
        ):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_json_object(raw)
