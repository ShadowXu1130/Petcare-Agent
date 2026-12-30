"""Local evaluation of care filters and two-source MCP evidence."""

import json
from pathlib import Path

import pytest

from backend.app.api.v1.routes import mcp_tools
from backend.app.db import database
from backend.app.services.mcp_client import MCPToolClient
from backend.app.retrieval import BM25Index, chunk_document, load_markdown_documents
from backend.app.services.mcp_agent import MCPToolCallingAgent
from backend.app.services.knowledge_service import KnowledgeService
from tests.integration import test_agent_action_graph
from tests.integration.test_demo_mcp_workflow import structured_result

PET_NAMES = (
    "Mochi",
    "Milo",
    "Luna",
    "Pepper",
    "Poppy",
    "Biscuit",
    "Bean",
    "Snow",
    "Nori",
    "Taro",
)
FILTERS = ("pet", "type", "time_window", "full_text", "pagination")
CROSS_CASES = ("visit", "feeding", "weight", "medication", "symptom")
EVENT_TYPES = {
    "visit": "appointment",
    **{key: key for key in CROSS_CASES if key != "visit"},
}
OWNER = {"X-API-Key": "test-default-household-key"}
FOREIGN = {"X-API-Key": "test-other-household-key"}


@pytest.fixture
def read_fixture(monkeypatch):
    fixture = test_agent_action_graph.AgentActionGraphAPITests()
    fixture.setUp()
    monkeypatch.setenv("KNOWLEDGE_RETRIEVER", "bm25")
    monkeypatch.setenv("PETCARE_DATABASE_BACKEND", "sqlite")
    monkeypatch.setenv("PETCARE_DATABASE_PATH", str(database.DATABASE_PATH))
    monkeypatch.setenv("PETCARE_DATA_DIRECTORY", str(database.DATA_DIRECTORY))
    monkeypatch.setenv("PETCARE_MCP_SERVERS_JSON", "{}")
    monkeypatch.setenv("PETCARE_MCP_HTTP_URL", "")
    monkeypatch.setattr(mcp_tools, "client", MCPToolClient())
    fixture.client.app.include_router(mcp_tools.router, prefix="/mcp")
    try:
        yield fixture
    finally:
        fixture.tearDown()


def create_event(fixture, pet, event_type, day, description, headers=OWNER):
    response = fixture.client.post(
        "/api/v1/care-events",
        headers=headers,
        json={
            "pet_name": pet,
            "event_type": event_type,
            "occurred_at": f"2030-01-{day:02}T08:00:00Z",
            "description": description,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


@pytest.mark.parametrize("pet", PET_NAMES)
@pytest.mark.parametrize("filter_name", FILTERS)
def test_household_read_contracts(read_fixture, pet, filter_name):
    fixture = read_fixture
    fixture.pets.create(household_id="default", name=pet, species="cat")
    fixture.pets.create(household_id="other", name=pet, species="cat")
    first = create_event(fixture, pet, "feeding", 1, f"{pet} unique morning record")
    second = create_event(fixture, pet, "weight", 3, f"{pet} weighing")
    create_event(fixture, "DouDou", "feeding", 2, "Other pet in same household")
    create_event(fixture, pet, "feeding", 4, "Foreign record", headers=FOREIGN)
    base = {"pet_name": pet}
    extra, expected = {
        "pet": ({}, [second, first]),
        "type": ({"event_type": "feeding"}, [first]),
        "time_window": ({"occurred_after": "2030-01-02T00:00:00Z"}, [second]),
        "full_text": ({"q": "unique morning"}, [first]),
        "pagination": ({"limit": 1, "offset": 1}, [first]),
    }[filter_name]
    response = fixture.client.get(
        "/api/v1/care-events", headers=OWNER, params={**base, **extra}
    )
    assert response.status_code == 200, response.text
    assert [item["id"] for item in response.json()] == expected


@pytest.mark.parametrize("pet", PET_NAMES)
@pytest.mark.parametrize("topic", CROSS_CASES)
def test_cross_domain_read_contracts(read_fixture, pet, topic):
    fixture = read_fixture
    for household in ("default", "other"):
        fixture.pets.create(household_id=household, name=pet, species="cat")
    event_id = create_event(
        fixture, pet, EVENT_TYPES[topic], 2, f"{pet} home {topic} observation"
    )
    create_event(
        fixture, pet, EVENT_TYPES[topic], 3, "Foreign observation", headers=FOREIGN
    )
    source_id = f"{pet.lower()}-{topic}"
    knowledge = KnowledgeService()
    for household, detail in (
        ("default", "owned clinic evidence"),
        ("other", "foreign clinic evidence"),
    ):
        knowledge.ingest_document(
            household_id=household,
            source_id=source_id,
            title=f"{pet} {topic} clinic note",
            source_type="owner_document",
            source_url=None,
            topic=topic,
            species="cat",
            trust_level="owner_document",
            verified_at=None,
            content=f"# Clinic record\n\n{pet} {topic} {detail}.",
        )

    def tool(name, arguments):
        response = fixture.client.post(
            "/mcp/tools/call",
            headers=OWNER,
            json={
                "name": name,
                "arguments": arguments,
            },
        )
        assert response.status_code == 200, response.text
        assert not response.json()["isError"], response.text
        return structured_result(response)

    care = tool("list_care_events", {"pet_name": pet, "limit": 10})
    assert [row["id"] for row in care] == [event_id]
    hits = tool(
        "search_knowledge",
        {
            "query": f"{pet} {topic} clinic evidence",
            "topic": topic,
            "species": "cat",
            "limit": 5,
        },
    )["results"]
    assert [row["source_id"] for row in hits] == [source_id]
    assert "owned clinic evidence" in hits[0]["text"]
    assert "foreign clinic evidence" not in hits[0]["text"]
    assert hits[0]["citation"].startswith(f"{pet} {topic} clinic note")


ROOT = Path(__file__).resolve().parents[2]
KNOWLEDGE_ROWS = [
    json.loads(line)
    for line in (ROOT / "evals/datasets/retrieval_v2.jsonl").read_text().splitlines()
]
KNOWLEDGE_CASES = [case for case in KNOWLEDGE_ROWS if case["relevant_source_ids"]][::3][
    :40
] + [case for case in KNOWLEDGE_ROWS if not case["relevant_source_ids"]][::3][:20]


@pytest.fixture(scope="module")
def knowledge_index():
    documents = load_markdown_documents(ROOT / "evals/fixtures/retrieval_v2_sources")
    return BM25Index(
        [chunk for document in documents for chunk in chunk_document(document)]
    ), {document.source_id: document for document in documents}


@pytest.mark.parametrize("case", KNOWLEDGE_CASES, ids=lambda case: case["id"])
def test_knowledge_answer_and_refusal_contracts(knowledge_index, case):
    index, documents = knowledge_index
    query = case["query"]
    hits = index.search(query, limit=3)
    passages = [
        {"source_id": doc.source_id, "citation": doc.title, "text": doc.content}
        for doc in (documents[hit.chunk.source_id] for hit in hits)
    ]
    expected = case["relevant_source_ids"]
    verifier = MCPToolCallingAgent
    if expected:
        doc = documents[expected[0]]
        prefix = "The latest " if case["query_type"] == "en_fact" else "演示家庭 "
        quote = next(
            line for line in doc.content.splitlines() if line.startswith(prefix)
        )
        draft = f"{quote}\nSource: {doc.title}"
        assert expected[0] in {entry["source_id"] for entry in passages}
        final = verifier._sanitize_knowledge_answer(
            query, draft, [("search_knowledge", {"results": passages})]
        )
        assert final == draft
    else:
        draft = "The veterinarian license was VX-98341."
        if passages:
            draft += f"\nSource: {passages[0]['citation']}"
        final = verifier._sanitize_knowledge_answer(
            query, draft, [("search_knowledge", {"results": passages})]
        )
        assert final == verifier._no_knowledge_answer(query)
