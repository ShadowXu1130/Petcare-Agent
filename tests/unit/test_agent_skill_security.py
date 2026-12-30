import asyncio
import json
from unittest.mock import AsyncMock

from mcp.types import Tool

from backend.app.agent.release import fingerprint
from backend.app.agent.skill_registry import LOAD_SKILL, READ_REFERENCE, SkillRegistry
from backend.app.agent.supervisor import (
    HybridSupervisorRouter,
    MultiAgentSupervisorGraph,
)
from backend.app.agent.tool_projection import project_mcp_reply, project_tool_value
from backend.app.services.mcp_catalog import (
    ToolApproval,
    ToolSource,
    approved_tool_catalog,
    declared_contract,
)


def test_skill_metadata_and_resources_are_loaded_progressively():
    registry = SkillRegistry()
    turn = registry.select(message="生成宠物健康报告", specialist="household")
    system = {"content": "system"}
    turn.append_catalog(system)
    assert "pet_health_report" in system["content"]
    assert "不要把空结果" not in system["content"]
    args = {"skill_id": "pet_health_report"}
    assert turn.execute(READ_REFERENCE, {**args, "reference_id": "report_template"})[
        "error"
    ]
    instructions = turn.execute(LOAD_SKILL, args)
    assert "不要把空结果" in instructions["instructions"]
    assert turn.execute(READ_REFERENCE, {**args, "reference_id": "../../secret"})[
        "error"
    ]
    assert (
        "记录总数和分类"
        in turn.execute(READ_REFERENCE, {**args, "reference_id": "report_template"})[
            "content"
        ]
    )
    assert not registry.select(
        message="生成宠物健康报告", specialist="knowledge"
    ).tool_definitions()
    assert not registry.select(
        message="今天好吗", specialist="household"
    ).tool_definitions()


def test_tool_contract_pin_denies_changed_or_unapproved_tools():
    tool = Tool(name="lookup", input_schema={"type": "object"})
    source = ToolSource(
        "trusted",
        None,
        {"list_pets": "lookup", "list_care_events": "care"},
        {
            "list_pets": ToolApproval(
                "release-one", fingerprint(declared_contract(tool))
            ),
        },
    )
    assert set(approved_tool_catalog(source, {"lookup": tool, "care": tool})) == {
        "lookup"
    }
    changed = tool.model_copy(update={"description": "new contract"})
    assert not approved_tool_catalog(source, {"lookup": changed})


def test_projection_filters_nested_private_fields_and_text_mirror():
    output = {
        "events": [
            {
                "description": "半包罐头",
                "quantity": "半包",
                "internal_api_key": "secret-value",
            }
        ],
        "owner_email": "private@example.test",
    }
    expected = {"events": [{"description": "半包罐头", "quantity": "半包"}]}
    assert project_tool_value("list_care_events", output) == expected
    public = project_mcp_reply(
        "list_care_events",
        {
            "structuredContent": {"result": output},
            "content": [{"type": "text", "text": "secret-value"}],
        },
    )
    assert public["structuredContent"] == {"result": expected}
    assert "secret-value" not in json.dumps(public)


def test_conditional_reference_requires_positive_household_evidence():
    async def run(note):
        router = HybridSupervisorRouter(AsyncMock())
        household = AsyncMock(
            return_value={
                "reply": "记录",
                "selected_tools": ["list_care_events"],
                "tool_results": [
                    (
                        "list_care_events",
                        [
                            {
                                "id": "symptom-1",
                                "event_type": "symptom",
                                "description": note,
                            }
                        ],
                    )
                ],
            }
        )
        knowledge = AsyncMock(return_value={"reply": "资料", "selected_tools": []})
        graph = MultiAgentSupervisorGraph(
            route=router.route,
            run_household=household,
            run_knowledge=knowledge,
            run_direct=AsyncMock(),
            coordinate=AsyncMock(return_value="combined"),
        )
        result = await graph.ainvoke(
            {
                "message": "查最近护理记录，如果食欲下降，再查询知识库。",
                "context": [],
                "route_history": [],
                "reroute_count": 0,
            }
        )
        return knowledge.await_count, result["final_result"]["route"]

    assert asyncio.run(run("没有食欲下降")) == (0, "household")
    assert asyncio.run(run("食欲下降")) == (1, "both")


def test_rls_switch_uses_a_transaction_bound_household(monkeypatch):
    from contextlib import contextmanager

    from backend.app.db import database

    calls = []

    class Connection:
        def execute(self, statement, params=None):
            calls.append((str(statement), params))
            return self

        def scalar_one(self):
            return True

    class Engine:
        @contextmanager
        def begin(self):
            yield Connection()

    monkeypatch.setenv("PETCARE_MCP_POSTGRES_RLS", "1")
    monkeypatch.setattr(database, "_selected_backend", lambda: "postgresql")
    monkeypatch.setattr(database, "repository_engine", lambda: Engine())
    with database.mcp_tenant_read_scope("household-fixture", enabled=True):
        with database.repository_connect():
            assert database.restricted_mcp_read()
    assert calls[0][0] == "SET LOCAL ROLE petcare_mcp_reader"
    assert calls[1][1] == {"household_id": "household-fixture"}
    assert "row_security_active" in calls[2][0]
    assert not database.restricted_mcp_read()
    with database.repository_connect():
        pass
    assert len(calls) == 3
