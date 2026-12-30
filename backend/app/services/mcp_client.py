"""Authenticated stdio and Streamable HTTP MCP clients."""

import json
import os
import re
import sys
from contextlib import AsyncExitStack, asynccontextmanager
from collections.abc import AsyncIterator, Awaitable, Callable
from hashlib import sha256
from math import isfinite
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx2

from mcp import ClientSession, StdioServerParameters, types
from mcp.client.streamable_http import streamable_http_client
from mcp.client.stdio import stdio_client
from mcp.shared.exceptions import MCPError
from mcp_types import CONNECTION_CLOSED, REQUEST_TIMEOUT

from backend.app.agent.release import fingerprint
from backend.app.agent.run_budget import (
    remaining_mcp_retry_seconds,
    reserve_mcp_attempt,
)
from backend.app.core.resilience import (
    AsyncCircuitBreaker,
    DependencyHTTPError,
    dependency_status,
    is_transient_dependency_error,
    is_transient_http_status,
    retry_async,
)

from backend.app.observability.traffic import (
    count_operation,
    dependency_attempt,
    mcp_trace_metadata,
)
from backend.app.services.mcp_catalog import (
    CatalogCache,
    ToolApproval,
    ToolSource,
    approved_tool_catalog,
    declared_contract,
    discover_tools,
)

PROJECT_ROOT = Path(__file__).resolve().parents[3]


class MCPClientError(RuntimeError):
    """Raised when the local MCP server cannot be reached or initialized."""


class _MCPHTTPTransport(httpx2.AsyncHTTPTransport):
    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        response = await super().handle_async_request(request)
        if request.method != "POST" or not is_transient_http_status(
            response.status_code
        ):
            return response
        # The SDK preserves a JSON-RPC error from a non-2xx response, but its
        # generic HTTP error discards both the upstream status and Retry-After.
        # It correlates the response to the originating POST using that request's ID.
        status_code = response.status_code
        retry_after = response.headers.get("Retry-After", "")[:128]
        await response.aclose()
        return httpx2.Response(
            status_code,
            json={
                "jsonrpc": "2.0",
                "id": None,
                "error": {
                    "code": -32000,
                    "message": "MCP upstream temporarily unavailable.",
                    "data": {"http_status": status_code, "retry_after": retry_after},
                },
            },
        )


def _transport_error(exc: MCPError) -> Exception:
    if exc.code == REQUEST_TIMEOUT:
        return TimeoutError("MCP request timed out.")
    if exc.code == CONNECTION_CLOSED:
        return ConnectionError("MCP connection closed.")
    data = exc.data
    if exc.code == -32000 and isinstance(data, dict):
        status_code = data.get("http_status")
        retry_after = data.get("retry_after")
        if type(status_code) is int and is_transient_http_status(status_code):
            return DependencyHTTPError(
                status_code, retry_after[:128] if isinstance(retry_after, str) else ""
            )
    return exc


def _mcp_error_is_transient(exc: Exception) -> bool:
    if isinstance(exc, ExceptionGroup):
        return all(_mcp_error_is_transient(error) for error in exc.exceptions)
    return is_transient_dependency_error(
        _transport_error(exc) if isinstance(exc, MCPError) else exc
    )


def _mcp_dependency_failure(exc: Exception) -> bool:
    if isinstance(exc, ExceptionGroup):
        return all(_mcp_dependency_failure(error) for error in exc.exceptions)
    if isinstance(exc, MCPError):
        exc = _transport_error(exc)
    # A caller's admission limit should not trip a source shared by households.
    return dependency_status(exc) != 429 and is_transient_dependency_error(exc)


async def _call_wire(session, name: str, arguments: dict):
    meta = mcp_trace_metadata()
    kwargs = (
        {"meta": meta} if meta and getattr(session, "protocol_version", None) else {}
    )
    with dependency_attempt("mcp"):
        try:
            return await session.call_tool(name, arguments, **kwargs)
        except MCPError as exc:
            error = _transport_error(exc)
            if error is exc:
                raise
            raise error from exc


class MCPRequestSession:
    """Authenticated request-scoped view over one initialized MCP session."""

    def __init__(
        self,
        *,
        api_key: str,
        session: ClientSession,
        tools: list[Any],
        allowed_tools: set[str],
        read_only_tools: set[str],
        read_retry_attempts: int,
        circuit_breaker: AsyncCircuitBreaker,
        wire_names: dict[str, str] | None = None,
        verify_catalog: Callable[[str], Awaitable[None]] | None = None,
        source_name: str = "local",
    ) -> None:
        self._api_key = api_key
        self._session = session
        self._tools = tools
        self._available_names = {tool.name for tool in tools}
        self._allowed_tools = allowed_tools
        self._read_only_tools = read_only_tools
        self._read_retry_attempts = read_retry_attempts
        self._circuit_breaker = circuit_breaker
        self._wire_names = wire_names or {}
        self._verify_catalog = verify_catalog
        self.source_name = source_name

    def _check_api_key(self, api_key: str) -> None:
        if api_key != self._api_key:
            raise ValueError("A request-scoped MCP session cannot change identity.")

    async def list_tools(self, *, api_key: str) -> dict[str, Any]:
        self._check_api_key(api_key)
        return {
            "tools": [
                tool.model_dump(mode="json", by_alias=True) for tool in self._tools
            ]
        }

    async def call_tool(
        self,
        *,
        api_key: str,
        name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        self._check_api_key(api_key)
        if name not in self._allowed_tools:
            raise ValueError(f"MCP tool '{name}' is not allowlisted.")
        if name not in self._available_names:
            raise ValueError(f"MCP tool '{name}' is not available on the server.")

        if self._verify_catalog is not None:
            await self._verify_catalog(name)

        async def operation():
            reserve_mcp_attempt()
            return await _call_wire(
                self._session, self._wire_names.get(name, name), arguments
            )

        try:
            result = await retry_async(
                lambda: self._circuit_breaker.call(
                    operation,
                    should_record_failure=_mcp_dependency_failure,
                ),
                on_retry=lambda *_: count_operation("mcp_retry"),
                attempts=(
                    self._read_retry_attempts if name in self._read_only_tools else 1
                ),
                remaining_seconds=remaining_mcp_retry_seconds,
            )
        except Exception as exc:
            raise MCPClientError(f"MCP tool '{name}' could not be called.") from exc
        return result.model_dump(mode="json", by_alias=True)


class RoutedMCPRequestSession:
    def __init__(self, sessions: dict[str, MCPRequestSession]) -> None:
        self._sessions = sessions

    async def list_tools(self, *, api_key: str) -> dict[str, Any]:
        tools = []
        catalog = {}
        for session in dict.fromkeys(self._sessions.values()):
            discovered = (await session.list_tools(api_key=api_key))["tools"]
            tools.extend(discovered)
            catalog[session.source_name] = discovered
        return {"tools": tools, "catalog_version": fingerprint(catalog)}

    async def call_tool(self, *, api_key: str, name: str, arguments: dict[str, Any]):
        session = self._sessions.get(name)
        if session is None:
            raise ValueError(f"MCP tool '{name}' is not registered for this request.")
        return await session.call_tool(api_key=api_key, name=name, arguments=arguments)


class MCPToolClient:
    """Launch the local MCP server, discover tools, and call an allowlisted tool."""

    ALLOWED_TOOLS = {
        "list_pets",
        "list_care_events",
        "summarize_care_events",
        "search_knowledge",
        "search_vet_clinics",
        "get_knowledge_source",
        "prepare_care_event",
        "confirm_care_event",
        "cancel_care_event",
    }
    READ_ONLY_TOOLS = {
        "list_pets",
        "list_care_events",
        "summarize_care_events",
        "search_knowledge",
        "search_vet_clinics",
        "get_knowledge_source",
    }
    SERVER_ENVIRONMENT = {
        "DATABASE_URL",
        "PETCARE_DATABASE_BACKEND",
        "PETCARE_MCP_POSTGRES_RLS",
        "PETCARE_DATABASE_PATH",
        "PETCARE_DATA_DIRECTORY",
        "PETCARE_AMAP_KEY",
        "KNOWLEDGE_RETRIEVER",
        "KNOWLEDGE_RERANKER",
        "KNOWLEDGE_EMBEDDING_BASE_URL",
        "KNOWLEDGE_EMBEDDING_MODEL",
        "KNOWLEDGE_EMBEDDING_TIMEOUT_SECONDS",
        "KNOWLEDGE_EMBEDDING_BATCH_SIZE",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
    }

    def __init__(
        self,
        *,
        read_retry_attempts: int | None = None,
        circuit_breaker: AsyncCircuitBreaker | None = None,
        request_timeout_seconds: float | None = None,
    ) -> None:
        self.read_retry_attempts = read_retry_attempts or int(
            os.environ.get("MCP_READ_RETRY_ATTEMPTS", "2")
        )
        if self.read_retry_attempts < 1:
            raise ValueError("read_retry_attempts must be at least 1")
        self.request_timeout_seconds = (
            request_timeout_seconds
            if request_timeout_seconds is not None
            else float(os.getenv("MCP_REQUEST_TIMEOUT_SECONDS", "40"))
        )
        if (
            not isfinite(self.request_timeout_seconds)
            or self.request_timeout_seconds <= 0
        ):
            raise ValueError("MCP request timeout must be positive and finite")
        self.circuit_breaker = circuit_breaker or AsyncCircuitBreaker(
            failure_threshold=int(os.environ.get("MCP_CIRCUIT_FAILURE_THRESHOLD", "3")),
            recovery_timeout_seconds=float(
                os.environ.get("MCP_CIRCUIT_RECOVERY_SECONDS", "20")
            ),
        )
        self._sources = self._read_sources()
        self._catalog = CatalogCache(float(os.getenv("MCP_CATALOG_TTL_SECONDS", "30")))
        self._source_breakers = {
            source.name: AsyncCircuitBreaker(
                failure_threshold=self.circuit_breaker.failure_threshold,
                recovery_timeout_seconds=self.circuit_breaker.recovery_timeout_seconds,
            )
            for source in self._sources
            if source.url is not None
        }

    @classmethod
    def _read_sources(cls) -> list[ToolSource]:
        configured = json.loads(os.getenv("PETCARE_MCP_SERVERS_JSON", "{}"))
        if not isinstance(configured, dict) or len(configured) > 8:
            raise ValueError("Configure up to eight trusted MCP HTTP servers.")
        default_url = os.getenv("PETCARE_MCP_HTTP_URL")
        approval_config = os.getenv("PETCARE_MCP_TOOL_APPROVALS_JSON")
        approvals = json.loads(approval_config) if approval_config is not None else None
        if approval_config is not None and not isinstance(approvals, dict):
            raise ValueError("MCP tool approvals must be keyed by source.")

        def source_approvals(name):
            if approvals is None:
                return None
            entries = approvals.get(name, {})
            if not isinstance(entries, dict):
                raise ValueError("MCP source approvals must be an object.")
            approved = {}
            for tool, entry in entries.items():
                if (
                    tool not in cls.READ_ONLY_TOOLS
                    or not isinstance(entry, dict)
                    or entry.get("status") not in {"approved", "revoked"}
                ):
                    raise ValueError("Invalid MCP tool approval.")
                if entry["status"] == "revoked":
                    continue
                version, digest = entry.get("version"), entry.get("contract_sha256")
                if (
                    not isinstance(version, str)
                    or not version.strip()
                    or not isinstance(digest, str)
                    or not re.fullmatch(r"[0-9a-f]{64}", digest)
                ):
                    raise ValueError(
                        "Approved MCP tools require a version and contract digest."
                    )
                approved[tool] = ToolApproval(version, digest)
            return approved

        sources = []
        remaining = set(cls.READ_ONLY_TOOLS)
        for source_name, item in configured.items():
            if (
                not isinstance(item, dict)
                or source_name in {"", "local", "primary"}
                or not isinstance(item.get("tools"), dict)
                or not item["tools"]
            ):
                raise ValueError(
                    "Each MCP server requires a unique name and tool routes."
                )
            routes = item["tools"]
            if (
                not set(routes) <= remaining
                or not all(
                    isinstance(target, str) and target.strip()
                    for target in routes.values()
                )
                or len(set(routes.values())) != len(routes)
            ):
                raise ValueError(
                    "MCP routes must uniquely map existing read-only tools per server."
                )
            sources.append(
                ToolSource(
                    source_name,
                    cls._http_url(item.get("url")),
                    routes,
                    source_approvals(source_name),
                )
            )
            remaining.difference_update(routes)
        if remaining:
            sources.append(
                ToolSource(
                    "primary" if default_url else "local",
                    cls._http_url(default_url) if default_url else None,
                    {name: name for name in sorted(remaining)},
                    source_approvals("primary") if default_url else None,
                )
            )
        return sources

    @staticmethod
    def _http_url(value: str | None) -> str:
        parsed = urlsplit(value or "")
        local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if (
            not parsed.hostname
            or parsed.username is not None
            or parsed.query
            or parsed.fragment
            or (parsed.scheme != "https" and not (local and parsed.scheme == "http"))
        ):
            raise ValueError(
                "MCP HTTP URLs require HTTPS or loopback HTTP, without credentials or queries."
            )
        return value

    @staticmethod
    def _server_parameters(
        api_key: str, *, read_only: bool = False
    ) -> StdioServerParameters:
        child_environment = {
            name: os.environ[name]
            for name in MCPToolClient.SERVER_ENVIRONMENT
            if name in os.environ
        }
        if child_environment.get("KNOWLEDGE_RETRIEVER", "").strip().lower() == "hybrid":
            for name in ("MODEL_API_KEY", "GEMINI_API_KEY"):
                if os.getenv(name):
                    child_environment[name] = os.environ[name]
        child_environment["PETCARE_MCP_API_KEY"] = api_key
        child_environment["PETCARE_MCP_MANAGED"] = "1"
        child_environment["PETCARE_MCP_READ_ONLY"] = "1" if read_only else "0"
        return StdioServerParameters(
            command=sys.executable,
            args=["-m", "mcp_server.server"],
            env=child_environment,
            cwd=PROJECT_ROOT,
        )

    @asynccontextmanager
    async def _open_source(
        self, *, api_key: str, source: ToolSource, read_only: bool
    ) -> AsyncIterator[MCPRequestSession]:
        key = (source.name, sha256(api_key.encode()).hexdigest())
        revision = 0
        live_catalog = None
        snapshot = {}
        advertised_revision = -1

        async def handle_notification(message):
            nonlocal revision
            if isinstance(message, types.ToolListChangedNotification):
                revision += 1
                self._catalog.invalidate(key)

        async with AsyncExitStack() as stack:
            breaker = self._source_breakers.get(source.name, self.circuit_breaker)

            async def initialize():
                if source.url is None:
                    transport = stdio_client(
                        self._server_parameters(api_key, read_only=read_only)
                    )
                else:
                    http = await stack.enter_async_context(
                        httpx2.AsyncClient(
                            headers={"X-API-Key": api_key},
                            timeout=self.request_timeout_seconds,
                            follow_redirects=False,
                            trust_env=False,
                            transport=_MCPHTTPTransport(trust_env=False),
                        )
                    )
                    transport = streamable_http_client(source.url, http_client=http)
                read, write = await stack.enter_async_context(transport)
                session = await stack.enter_async_context(
                    ClientSession(
                        read,
                        write,
                        read_timeout_seconds=self.request_timeout_seconds,
                        message_handler=handle_notification,
                    )
                )
                await session.initialize()
                return session

            async def refresh():
                nonlocal live_catalog, advertised_revision
                for _ in range(2):
                    generation = revision
                    catalog = approved_tool_catalog(
                        source, await discover_tools(session)
                    )
                    if generation == revision:
                        live_catalog = catalog
                        advertised_revision = generation
                        if source.url is not None:
                            self._catalog.put(key, catalog)
                        return catalog
                raise MCPClientError("MCP tool catalog kept changing during discovery.")

            try:
                session = await breaker.call(
                    initialize, should_record_failure=_mcp_dependency_failure
                )
                # Local subprocesses are cheap to discover and use the session's
                # catalog immediately. Cache only trusted remote tool metadata.
                snapshot = self._catalog.get(key) if source.url else None
                count_operation(
                    "mcp_catalog_hit" if snapshot is not None else "mcp_catalog_miss"
                )
                if snapshot is None:
                    snapshot = await breaker.call(
                        refresh, should_record_failure=_mcp_dependency_failure
                    )
            except Exception as exc:
                raise MCPClientError(
                    f"Could not initialize MCP source '{source.name}'."
                ) from exc

            async def verify_catalog(name):
                nonlocal live_catalog
                cache_invalidated = (
                    source.url is not None
                    and self._catalog.ttl_seconds > 0
                    and self._catalog.get(key) != live_catalog
                )
                if (
                    live_catalog is None
                    or revision != advertised_revision
                    or cache_invalidated
                ):
                    try:
                        await breaker.call(
                            refresh, should_record_failure=_mcp_dependency_failure
                        )
                    except Exception as exc:
                        raise MCPClientError(
                            "Could not refresh MCP tool definitions."
                        ) from exc
                wire = source.wire_name(name)
                current = live_catalog.get(wire)
                if current is None or declared_contract(current) != declared_contract(
                    snapshot[wire]
                ):
                    raise MCPClientError(
                        "MCP tool contract changed during the request."
                    )

            yield MCPRequestSession(
                api_key=api_key,
                session=session,
                tools=source.definitions(snapshot),
                allowed_tools=set(source.routes),
                read_only_tools=self.READ_ONLY_TOOLS,
                read_retry_attempts=self.read_retry_attempts,
                circuit_breaker=breaker,
                wire_names=source.routes,
                verify_catalog=verify_catalog,
                source_name=source.name,
            )

    @asynccontextmanager
    async def request_session(
        self, *, api_key: str
    ) -> AsyncIterator[RoutedMCPRequestSession]:
        async with AsyncExitStack() as stack:
            routes = {}
            for source in self._sources:
                session = await stack.enter_async_context(
                    self._open_source(api_key=api_key, source=source, read_only=True)
                )
                routes.update(dict.fromkeys(source.routes, session))
            yield RoutedMCPRequestSession(routes)

    async def list_tools(self, *, api_key: str) -> dict[str, Any]:
        async def operation() -> dict[str, Any]:
            async with stdio_client(self._server_parameters(api_key)) as (read, write):
                async with ClientSession(
                    read, write, read_timeout_seconds=self.request_timeout_seconds
                ) as session:
                    await session.initialize()
                    tools = await discover_tools(session)
                    return {
                        "tools": [
                            tool.model_dump(mode="json", by_alias=True)
                            for tool in tools.values()
                        ]
                    }

        try:
            local = await retry_async(
                lambda: self.circuit_breaker.call(
                    operation,
                    should_record_failure=_mcp_dependency_failure,
                ),
                attempts=self.read_retry_attempts,
                should_retry=_mcp_error_is_transient,
            )
        except Exception as exc:
            raise MCPClientError("Could not initialize the local MCP server.") from exc

        remote = [source for source in self._sources if source.url is not None]
        if not remote:
            return local
        remote_names = {name for source in remote for name in source.routes}
        tools = [tool for tool in local["tools"] if tool["name"] not in remote_names]
        for source in remote:
            async with self._open_source(
                api_key=api_key, source=source, read_only=True
            ) as session:
                tools.extend((await session.list_tools(api_key=api_key))["tools"])
        return {"tools": tools}

    async def call_tool(
        self,
        *,
        api_key: str,
        name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        if name not in self.ALLOWED_TOOLS:
            raise ValueError(f"MCP tool '{name}' is not allowlisted.")

        for source in self._sources:
            if source.url is not None and name in source.routes:
                async with self._open_source(
                    api_key=api_key, source=source, read_only=True
                ) as session:
                    return await session.call_tool(
                        api_key=api_key, name=name, arguments=arguments
                    )

        async def operation() -> dict[str, Any]:
            reserve_mcp_attempt()
            async with stdio_client(self._server_parameters(api_key)) as (read, write):
                async with ClientSession(
                    read, write, read_timeout_seconds=self.request_timeout_seconds
                ) as session:
                    await session.initialize()
                    available = await discover_tools(session)
                    if name not in available:
                        raise ValueError(
                            f"MCP tool '{name}' is not available on the server."
                        )
                    result = await _call_wire(session, name, arguments)
                    return result.model_dump(mode="json", by_alias=True)

        try:
            attempts = self.read_retry_attempts if name in self.READ_ONLY_TOOLS else 1
            return await retry_async(
                lambda: self.circuit_breaker.call(
                    operation,
                    should_record_failure=_mcp_dependency_failure,
                ),
                attempts=attempts,
                on_retry=lambda *_: count_operation("mcp_retry"),
                remaining_seconds=remaining_mcp_retry_seconds,
            )
        except ValueError:
            raise
        except Exception as exc:
            raise MCPClientError(f"MCP tool '{name}' could not be called.") from exc
