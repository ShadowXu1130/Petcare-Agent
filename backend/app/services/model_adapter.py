"""Transport boundary for model completion providers."""

import json
from contextlib import contextmanager
from contextvars import ContextVar, Token
from math import isfinite
from typing import Any, AsyncIterator, Protocol

import httpx

from backend.app.core.resilience import (
    is_transient_dependency_error,
    retry_after_seconds,
)


class MCPAgentError(RuntimeError):
    """Raised when model-based MCP tool selection cannot complete safely."""


class ModelTransportError(MCPAgentError):
    """Raised when the model connection fails, times out or is interrupted."""


def model_rate_limit_details(exc: Exception) -> dict[str, str | float]:
    """Expose only allowlisted diagnostics from a provider's HTTP 429."""
    cause = exc.__cause__ or exc
    if (
        not isinstance(cause, httpx.HTTPStatusError)
        or cause.response.status_code != 429
    ):
        return {}
    delay = retry_after_seconds(cause)
    if not isfinite(delay):
        delay = 0.0
    category = "unknown_limit"
    try:
        payload = cause.response.json()
    except (ValueError, httpx.ResponseNotRead):
        payload = None
    error = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(error, dict):
        codes = [error.get("code"), error.get("type")]
        if any(
            code in ("insufficient_quota", "billing_hard_limit_reached")
            for code in codes
        ):
            category = "quota_exhausted"
        elif any(code in ("rate_limit_exceeded", "rate_limit_error") for code in codes):
            category = "request_rate"
        details = error.get("details")
        for detail in details if isinstance(details, list) else []:
            if (
                not isinstance(detail, dict)
                or detail.get("@type") != "type.googleapis.com/google.rpc.QuotaFailure"
            ):
                continue
            violations = detail.get("violations")
            for violation in violations if isinstance(violations, list) else []:
                if not isinstance(violation, dict):
                    continue
                quota_id = str(violation.get("quotaId", "")).lower()
                if violation.get("quotaValue") in (0, "0") or "perday" in quota_id:
                    category = "quota_exhausted"
                elif "perminute" in quota_id and category != "quota_exhausted":
                    category = "request_rate"
    return {
        "provider_limit": category,
        **({"provider_retry_after_seconds": delay} if delay > 0 else {}),
    }


class ModelOutputTruncated(MCPAgentError):
    """The provider stopped before completing generation."""


@contextmanager
def unpack_graph_model_errors():
    """Preserve domain errors wrapped by LangGraph's task groups."""
    try:
        yield
    except ExceptionGroup as group:
        matched, unexpected = group.split(MCPAgentError)
        if unexpected is not None:
            raise
        while isinstance(matched, ExceptionGroup) and len(matched.exceptions) == 1:
            matched = matched.exceptions[0]
        if not isinstance(matched, MCPAgentError):
            raise
        raise matched from matched.__cause__


_stream_usage: ContextVar[dict[str, int] | None] = ContextVar(
    "stream_token_usage", default=None
)


def capture_stream_usage(target: dict[str, int]) -> Token:
    return _stream_usage.set(target)


def reset_stream_usage(token: Token) -> None:
    _stream_usage.reset(token)


def record_stream_usage(usage: Any) -> None:
    target = _stream_usage.get()
    if target is None or not isinstance(usage, dict):
        return
    for name in ("prompt_tokens", "completion_tokens", "total_tokens"):
        amount = usage.get(name)
        if type(amount) is int and amount >= 0:
            target[name] = amount


def check_finish_reason(reason: Any) -> None:
    if reason in ("length", "max_tokens", "MAX_TOKENS"):
        raise ModelOutputTruncated("模型输出达到长度上限，未生成完整结果。")
    if reason == "content_filter":
        raise MCPAgentError("模型服务未返回完整结果。")


def parse_json_object(raw: str) -> dict[str, Any]:
    def unique_fields(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    def invalid_constant(value):
        raise ValueError(f"Invalid JSON constant: {value}")

    def finite_float(raw_value: str) -> float:
        value = float(raw_value)
        if not isfinite(value):
            raise ValueError("Non-finite JSON number")
        return value

    value = json.loads(
        raw,
        object_pairs_hook=unique_fields,
        parse_constant=invalid_constant,
        parse_float=finite_float,
    )
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


class ModelAdapter(Protocol):
    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = None,
    ) -> dict[str, Any]: ...

    def stream(self, messages: list[dict[str, Any]]) -> AsyncIterator[str]: ...


class OpenAICompatibleModelAdapter:
    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str | None,
        timeout_seconds: float,
        max_output_tokens: int = 2000,
        output_token_field: str = "max_tokens",
    ):
        self.url = f"{base_url.rstrip('/')}/chat/completions"
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        if max_output_tokens < 1 or output_token_field not in (
            "max_tokens",
            "max_completion_tokens",
        ):
            raise ValueError("Invalid provider output token configuration")
        self.output_limit = {output_token_field: max_output_tokens}

    def _body(self, messages: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "model": self.model,
            "temperature": 0,
            "messages": messages,
            **self.output_limit,
        }

    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = None,
    ) -> dict[str, Any]:
        body = self._body(messages)
        if tools is not None:
            body["tools"] = tools
            body["tool_choice"] = tool_choice or "auto"
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                response = await client.post(self.url, json=body, headers=self.headers)
                response.raise_for_status()
                return parse_json_object(response.content.decode("utf-8"))
        except httpx.HTTPStatusError as exc:
            error = (
                ModelTransportError
                if is_transient_dependency_error(exc)
                else MCPAgentError
            )
            raise error(
                f"The model provider returned HTTP {exc.response.status_code}."
            ) from exc
        except httpx.RequestError as exc:
            raise ModelTransportError(
                "The model provider could not be reached or timed out."
            ) from exc
        except ValueError as exc:
            raise MCPAgentError("The model provider returned invalid JSON.") from exc

    async def stream(self, messages: list[dict[str, Any]]) -> AsyncIterator[str]:
        # Buffer this bounded completion until upstream confirms it is complete.
        chunks: list[str] = []
        finished = False
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                async with client.stream(
                    "POST",
                    self.url,
                    json={**self._body(messages), "stream": True},
                    headers={**self.headers, "Accept": "text/event-stream"},
                ) as response:
                    response.raise_for_status()
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            finished = True
                            break
                        payload = parse_json_object(data)
                        record_stream_usage(payload.get("usage"))
                        if payload.get("error"):
                            raise MCPAgentError(
                                "The model provider returned a streaming error."
                            )
                        choices = payload.get("choices")
                        if not choices:
                            continue
                        choice = choices[0]
                        reason = choice.get("finish_reason")
                        check_finish_reason(reason)
                        if reason and reason != "stop":
                            raise MCPAgentError(
                                "The model did not finish a text response."
                            )
                        finished = finished or reason == "stop"
                        content = (choice.get("delta") or {}).get("content")
                        if isinstance(content, str) and content:
                            chunks.append(content)
                        elif isinstance(content, list):
                            chunks.extend(
                                part["text"]
                                for part in content
                                if isinstance(part, dict)
                                and isinstance(part.get("text"), str)
                                and part["text"]
                            )
        except httpx.HTTPStatusError as exc:
            error = (
                ModelTransportError
                if is_transient_dependency_error(exc)
                else MCPAgentError
            )
            raise error(
                f"The model provider returned HTTP {exc.response.status_code}."
            ) from exc
        except httpx.RequestError as exc:
            raise ModelTransportError(
                "The model provider stream was interrupted or timed out."
            ) from exc
        except (ValueError, TypeError, AttributeError, KeyError) as exc:
            raise MCPAgentError(
                "The model provider returned invalid streaming data."
            ) from exc
        if not finished:
            raise ModelTransportError(
                "The model provider stream ended before completion."
            )
        if not chunks:
            raise MCPAgentError(
                "The model provider returned an empty streaming answer."
            )
        for chunk in chunks:
            yield chunk
