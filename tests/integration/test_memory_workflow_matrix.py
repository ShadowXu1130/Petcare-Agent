"""Exercise memory mutations and conversational recall in fresh households."""

import pytest
from sqlalchemy import update

from backend.app.api.v1.routes import agent as agent_routes
from backend.app.db import database
from backend.app.db.models import AgentMemory
from tests.integration import test_memories

MEMORY_TOPICS = (
    "feeding",
    "grooming",
    "walking",
    "litter",
    "travel",
    "clinic",
    "sleep",
    "play",
    "supplies",
    "weight",
)
TRANSITIONS = ("update", "delete", "restore", "expire")


@pytest.fixture
def memory_client():
    fixture = test_memories.MemoryAPITests()
    fixture.setUp()
    try:
        yield fixture.client
    finally:
        fixture.tearDown()


@pytest.mark.parametrize("topic", MEMORY_TOPICS)
@pytest.mark.parametrize("transition", TRANSITIONS)
def test_memory_mutation_and_recall(memory_client, topic, transition):
    owner = {"X-API-Key": "default-memory-key"}
    foreign = {"X-API-Key": "other-memory-key"}
    query = f"Mochi {topic}"
    original = f"Mochi {topic} original preference"
    revised = f"Mochi {topic} revised preference"
    payload = {"key": f"mochi-{topic}", "content": original, "tags": ["Mochi", topic]}

    def recall(household):
        messages, _ = agent_routes.load_chat_context(None, household, query)
        return "\n".join(message["content"] for message in messages)

    response = memory_client.post("/memories", headers=owner, json=payload)
    assert response.status_code == 201, response.text
    row = response.json()
    url = f"/memories/by-id/{row['id']}"
    assert original in recall("default")
    assert original not in recall("other")
    assert memory_client.delete(url, headers=foreign).status_code == 404

    if transition in {"update", "restore"}:
        response = memory_client.post(
            "/memories",
            headers=owner,
            json={**payload, "content": revised, "expected_version": row["version"]},
        )
        assert response.status_code == 201, response.text
        updated = response.json()
        assert revised in recall("default")
        assert original not in recall("default")
        if transition == "restore":
            response = memory_client.post(
                f"{url}/restore",
                headers=owner,
                json={
                    "revision": row["version"],
                    "expected_version": updated["version"],
                },
            )
            assert response.status_code == 200, response.text
            assert response.json()["version"] == updated["version"] + 1
    elif transition == "delete":
        assert memory_client.delete(url, headers=owner).status_code == 204
    else:
        from datetime import datetime, timezone

        with database.repository_connect() as connection:
            connection.execute(
                update(AgentMemory)
                .where(AgentMemory.household_id == "default")
                .values(expires_at=datetime(2020, 1, 1, tzinfo=timezone.utc))
            )

    current_context = recall("default")
    assert (original in current_context) == (transition == "restore")
    assert (revised in current_context) == (transition == "update")
    assert original not in recall("other")
    assert revised not in recall("other")
