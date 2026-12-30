"""Optional authenticated, read-only MCP Streamable HTTP entry point."""

import os
from contextlib import asynccontextmanager

from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.responses import JSONResponse

from backend.app.agent.tool_authorization import TOOL_SECURITY
from backend.app.core.mcp_limits import MCPAdmission
from backend.app.core.mcp_identity import MemberTokenVerifier, http_member

from mcp_server.server import (
    get_knowledge_source,
    household_repository,
    http_household,
    initialize_database,
    list_care_events,
    list_pets,
    measure_tool_request,
    search_knowledge,
    search_vet_clinics,
    summarize_care_events,
)


@asynccontextmanager
async def lifespan(_server):
    await run_in_threadpool(initialize_database)
    yield


class MemberScopedMCPServer(MCPServer):
    async def list_tools(self):
        tools = await super().list_tools()
        member = http_member.get()
        if member is None:
            return tools
        return [
            tool
            for tool in tools
            if tool.name in TOOL_SECURITY
            and TOOL_SECURITY[tool.name].permission in member.permissions
        ]


server = MemberScopedMCPServer(
    "PetCare Agent", version="2", lifespan=lifespan, middleware=[measure_tool_request]
)
for tool in (
    list_pets,
    list_care_events,
    summarize_care_events,
    search_knowledge,
    get_knowledge_source,
    search_vet_clinics,
):
    server.add_tool(tool, annotations=ToolAnnotations(read_only_hint=True))


def _allowlist(variable: str) -> list[str]:
    return [item.strip() for item in os.getenv(variable, "").split(",") if item.strip()]


class HouseholdAuthentication:
    def __init__(
        self, app, verifier=None, require_member=False, admission=None
    ) -> None:
        self.app = app
        self.verifier = verifier
        self.require_member = require_member
        self.admission = admission

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        keys = headers.getlist("x-api-key")
        authorization = headers.getlist("authorization")
        household = None
        member = None
        if (
            authorization
            and len(authorization) == 1
            and not keys
            and self.verifier is not None
        ):
            scheme, _, token = authorization[0].partition(" ")
            if scheme.casefold() == "bearer":
                member = self.verifier.verify(token)
                if member and await run_in_threadpool(
                    household_repository.exists, member.household_id
                ):
                    household = member.household_id
        elif (
            not authorization
            and not self.require_member
            and len(keys) == 1
            and 0 < len(keys[0]) <= 512
        ):
            household = await run_in_threadpool(
                household_repository.resolve_api_key, keys[0]
            )
        if household is None:
            await JSONResponse(
                {"detail": "Invalid MCP credentials."},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )(scope, receive, send)
            return
        if self.admission is not None and not self.admission.acquire(household):
            await JSONResponse(
                {"detail": "MCP request capacity exceeded."},
                status_code=429,
                headers={"Retry-After": str(self.admission.retry_after_seconds)},
            )(scope, receive, send)
            return
        identity = http_household.set(household)
        member_context = http_member.set(member)
        try:
            await self.app(scope, receive, send)
        finally:
            http_member.reset(member_context)
            http_household.reset(identity)
            if self.admission is not None:
                self.admission.release(household)


def create_app():
    hosts = _allowlist("PETCARE_MCP_ALLOWED_HOSTS")
    origins = _allowlist("PETCARE_MCP_ALLOWED_ORIGINS")
    security = None
    if hosts or origins:
        security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[
                "localhost",
                "127.0.0.1",
                "localhost:*",
                "127.0.0.1:*",
                *hosts,
            ],
            allowed_origins=["http://localhost:*", "http://127.0.0.1:*", *origins],
        )
    app = server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=security,
        max_request_body_size=131072,
    )
    verifier = MemberTokenVerifier.from_environment()
    require_member = os.getenv("PETCARE_MCP_REQUIRE_MEMBER_TOKEN") == "1"
    if require_member and verifier is None:
        raise ValueError("MCP member tokens are required but no issuer is configured.")
    app.add_middleware(
        HouseholdAuthentication,
        verifier=verifier,
        require_member=require_member,
        admission=MCPAdmission(
            per_minute=int(os.getenv("PETCARE_MCP_REQUESTS_PER_MINUTE", "240")),
            burst=int(os.getenv("PETCARE_MCP_BURST", "40")),
            concurrency=int(os.getenv("PETCARE_MCP_MAX_INFLIGHT", "8")),
        ),
    )
    return app


app = create_app()
