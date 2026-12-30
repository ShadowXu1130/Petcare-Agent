"""Translate the internal completion contract to Anthropic's Messages API."""

import json
from typing import Any, AsyncIterator

import httpx

from backend.app.core.resilience import is_transient_dependency_error

from backend.app.services.model_adapter import (
    MCPAgentError,
    ModelTransportError,
    check_finish_reason,
    parse_json_object,
    record_stream_usage,
)


class AnthropicModelAdapter:
    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str | None,
        timeout_seconds: float,
        max_output_tokens: int,
    ) -> None:
        self.url = f"{base_url.rstrip('/')}/messages"
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.max_output_tokens = max_output_tokens
        self.headers = {"anthropic-version": "2023-06-01"}
        if api_key:
            self.headers["x-api-key"] = api_key

    @staticmethod
    def _messages(messages: list[dict[str, Any]]) -> tuple[str, list[dict]]:
        prompts = []
        turns = []
        for message in messages:
            role, content = message["role"], message.get("content")
            if role == "system":
                prompts.append(content or "")
                continue
            if role == "tool":
                role = "user"
                blocks = [
                    {
                        "type": "tool_result",
                        "tool_use_id": message["tool_call_id"],
                        "content": content or "",
                        "is_error": (content or "").startswith('{"status": "error"'),
                    }
                ]
            else:
                blocks = [{"type": "text", "text": content}] if content else []
                for call in message.get("tool_calls") or []:
                    raw = call["function"]["arguments"]
                    try:
                        arguments = (
                            parse_json_object(raw) if isinstance(raw, str) else raw
                        )
                    except (ValueError, TypeError) as exc:
                        raise MCPAgentError(
                            "Invalid stored Anthropic tool arguments."
                        ) from exc
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": call["id"],
                            "name": call["function"]["name"],
                            "input": arguments,
                        }
                    )
            if not blocks:
                continue
            if turns and turns[-1]["role"] == role:
                turns[-1]["content"].extend(blocks)
            else:
                turns.append({"role": role, "content": blocks})
        return "\n\n".join(prompts), turns

    def _request_body(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict] | None,
        tool_choice: str | None,
    ) -> dict:
        system, turns = self._messages(messages)
        body = {
            "model": self.model,
            "max_tokens": self.max_output_tokens,
            "messages": turns,
        }
        if system:
            body["system"] = system
        if tools:
            body["tools"] = [
                {
                    "name": tool["function"]["name"],
                    "description": tool["function"]["description"],
                    "input_schema": tool["function"]["parameters"],
                }
                for tool in tools
            ]
            body["tool_choice"] = {
                "type": "any" if tool_choice == "required" else tool_choice or "auto",
            }
        return body

    @staticmethod
    def _completion(response: dict[str, Any]) -> dict[str, Any]:
        reason = response.get("stop_reason")
        check_finish_reason(reason)
        if reason not in {"end_turn", "stop_sequence", "tool_use"}:
            raise MCPAgentError("The Anthropic model did not return a complete answer.")
        try:
            blocks = response["content"]
            text = "".join(block["text"] for block in blocks if block["type"] == "text")
            tool_blocks = [block for block in blocks if block["type"] == "tool_use"]
            if any(not isinstance(block["input"], dict) for block in tool_blocks):
                raise TypeError("Tool inputs must be objects")
            tool_calls = [
                {
                    "id": block["id"],
                    "type": "function",
                    "function": {
                        "name": block["name"],
                        "arguments": json.dumps(block["input"], ensure_ascii=False),
                    },
                }
                for block in tool_blocks
            ]
        except (TypeError, KeyError) as exc:
            raise MCPAgentError("The Anthropic response had invalid content.") from exc
        if bool(tool_calls) != (reason == "tool_use"):
            raise MCPAgentError("The Anthropic tool response was incomplete.")
        usage = response.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        input_tokens = usage.get("input_tokens")
        output_tokens = usage.get("output_tokens")
        return {
            "choices": [
                {
                    "finish_reason": "tool_calls" if tool_calls else "stop",
                    "message": {
                        "role": "assistant",
                        "content": text or None,
                        **({"tool_calls": tool_calls} if tool_calls else {}),
                    },
                }
            ],
            "usage": {
                "prompt_tokens": input_tokens,
                "completion_tokens": output_tokens,
            },
        }

    async def complete(self, messages, *, tools=None, tool_choice=None):
        body = self._request_body(messages, tools, tool_choice)
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                response = await client.post(self.url, headers=self.headers, json=body)
                response.raise_for_status()
                payload = parse_json_object(response.content.decode("utf-8"))
        except httpx.HTTPStatusError as exc:
            error = (
                ModelTransportError
                if is_transient_dependency_error(exc)
                else MCPAgentError
            )
            raise error(
                f"The Anthropic model provider returned HTTP {exc.response.status_code}."
            ) from exc
        except httpx.RequestError as exc:
            raise ModelTransportError("The Anthropic model connection failed.") from exc
        except ValueError as exc:
            raise MCPAgentError("The Anthropic model returned invalid JSON.") from exc
        return self._completion(payload)

    async def stream(self, messages: list[dict[str, Any]]) -> AsyncIterator[str]:
        # The application publishes only verified, complete replies over SSE.
        result = await self.complete(messages)
        record_stream_usage(result.get("usage"))
        message = result["choices"][0]["message"]
        if message.get("tool_calls") or not message.get("content"):
            raise MCPAgentError(
                "The model provider returned an empty streaming answer."
            )
        yield message["content"]
