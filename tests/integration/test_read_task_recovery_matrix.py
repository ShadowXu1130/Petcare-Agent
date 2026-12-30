"""Exercise read task recovery through authenticated API and persisted leases."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import update

from backend.app.agent.react_graph import (
    IncompatibleReadCheckpoint,
    InvalidatedReadEvidence,
)
from backend.app.api.v1.routes import agent as routes
from backend.app.db import database
from backend.app.db.models.supporting import AgentReadTask
from backend.app.services.mcp_agent import ModelTransportError
from backend.app.services.read_tasks import (
    MAX_ATTEMPTS,
    claim_read_task,
    settle_read_task,
)
from tests.integration import test_memories

CASES = (
    ("household", "查 Mochi 的喂食记录。"),
    ("household", "查 Milo 的体重记录。"),
    ("household", "查 Mochi 的就诊日期。"),
    ("household", "查 Milo 的散步记录。"),
    ("household", "查 Mochi 的梳毛记录。"),
    ("knowledge", "从诊所笔记核对 Mochi 的体重。"),
    ("knowledge", "从资料里查 Mochi 的就诊原因。"),
    ("knowledge", "从知识库核对 Milo 的就诊日期。"),
    ("knowledge", "从资料中查询 Mochi 的疫苗品牌。"),
    ("knowledge", "从知识库查询 Milo 的护理说明。"),
)
FAULTS = (
    "interrupted_request",
    "expired_worker_lease",
    "exhausted_attempts",
    "invalidated_evidence",
    "incompatible_checkpoint",
)


@pytest.fixture
def task_client():
    fixture = test_memories.MemoryAPITests()
    fixture.setUp()
    try:
        yield fixture.client
    finally:
        fixture.tearDown()


@pytest.mark.parametrize("specialist,message", CASES)
@pytest.mark.parametrize("fault", FAULTS)
def test_read_task_recovers_or_pauses_at_persisted_boundary(
    task_client, specialist, message, fault
):
    owner = {"X-API-Key": "default-memory-key"}
    foreign = {"X-API-Key": "other-memory-key"}
    answer = AsyncMock(return_value={"reply": "可交付的合成结果", "selected_tools": []})
    agent = SimpleNamespace(checkpointing=True, run_timeout_seconds=15, answer=answer)
    with patch.object(routes, "agent", agent):
        created = task_client.post(
            "/agent/read-tasks",
            headers=owner,
            json={
                "specialist": specialist,
                "message": message,
            },
        )
        assert created.status_code == 201, created.text
        task = created.json()
        assert task["status"] == "ready"
        url = f"/agent/read-tasks/{task['id']}"
        advance = f"{url}/advance"
        assert task_client.get(url, headers=foreign).status_code == 404
        assert task_client.post(advance, headers=foreign).status_code == 404
        answer.assert_not_awaited()

        if fault == "interrupted_request":
            answer.side_effect = ModelTransportError(
                "Simulated interrupted model request"
            )
            interrupted = task_client.post(advance, headers=owner)
            assert interrupted.status_code == 503, interrupted.text
            resumable = task_client.get(url, headers=owner).json()
            assert resumable["status"] == "ready"
            assert resumable["attempts"] == 1
            answer.side_effect = None
        elif fault == "expired_worker_lease":
            key_id = routes.households.active_key_id(
                household_id="default", api_key=owner["X-API-Key"]
            )
            old_lease = claim_read_task(
                "default", task["id"], 60, approving_key_id=key_id
            )
            assert old_lease
            active = task_client.post(advance, headers=owner)
            assert active.status_code == 409, active.text
            answer.assert_not_awaited()
            with database.repository_connect() as connection:
                connection.execute(
                    update(AgentReadTask)
                    .where(
                        AgentReadTask.id == task["id"],
                        AgentReadTask.household_id == "default",
                    )
                    .values(
                        lease_until=datetime.now(timezone.utc) - timedelta(seconds=1)
                    )
                )
        elif fault == "exhausted_attempts":
            answer.side_effect = ModelTransportError("Simulated repeated outage")
            for _ in range(MAX_ATTEMPTS):
                retry = task_client.post(advance, headers=owner)
                assert retry.status_code == 503, retry.text
        elif fault == "invalidated_evidence":
            answer.side_effect = InvalidatedReadEvidence(
                "Simulated evidence invalidation"
            )
        else:
            answer.side_effect = IncompatibleReadCheckpoint(
                "Simulated incompatible checkpoint"
            )

        response = task_client.post(advance, headers=owner)
        assert response.status_code == 200, response.text
        saved = response.json()
        expected = {
            "invalidated_evidence": ("paused", "evidence_invalidated", 1, 1),
            "incompatible_checkpoint": ("paused", "incompatible_checkpoint", 1, 1),
            "exhausted_attempts": (
                "paused",
                "attempt_limit",
                MAX_ATTEMPTS,
                MAX_ATTEMPTS,
            ),
            "interrupted_request": ("completed", None, 2, 2),
            "expired_worker_lease": ("completed", None, 2, 1),
        }[fault]
        assert (
            saved["status"],
            saved["stop_reason"],
            saved["attempts"],
            answer.await_count,
        ) == expected
        assert bool(saved["answer"]) == (saved["status"] == "completed")
        if fault == "expired_worker_lease":
            assert not settle_read_task(
                "default", task["id"], old_lease, result={"reply": "stale"}
            )
        assert task_client.get(url, headers=owner).json() == saved
        assert task_client.post(advance, headers=owner).json() == saved
        assert answer.await_count == expected[3]
