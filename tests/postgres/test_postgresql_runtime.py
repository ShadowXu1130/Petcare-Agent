"""PostgreSQL-only repository and reminder concurrency integration coverage."""

from concurrent.futures import ThreadPoolExecutor
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from threading import Barrier, Event
import unittest
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import delete, select, text, update
from fastapi import HTTPException
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.agent.checkpoint import SQLAlchemyCheckpointSaver
from backend.app.agent.react_graph import (
    BoundedReActGraph,
    IncompatibleReadCheckpoint,
    SpecialistExecutionGraph,
)
from backend.app.api.v1.routes import agent as agent_routes
from backend.app.db import database
from backend.app.db.models import (
    AgentConversation,
    AgentGraphCheckpoint,
    AgentGraphThread,
    AgentGraphWrite,
    CareEvent,
    Household,
    HouseholdAPIKey,
    KnowledgeChunk as KnowledgeChunkRow,
    KnowledgeDocument as KnowledgeDocumentRow,
    Pet,
    PushSubscription,
    Reminder,
    ReminderDeliveryHistory,
    ToolCallRecord,
)
from backend.app.db.repositories.care_event_repository import CareEventRepository
from backend.app.db.repositories.knowledge_repository import KnowledgeRepository
from backend.app.db.repositories.pet_repository import PetRepository
from backend.app.db.repositories.reminder_repository import ReminderRepository
from backend.app.db.models.supporting import AgentReadTask, AgentStreamEvent
from backend.app.retrieval.documents import KnowledgeChunk, KnowledgeDocument
from backend.app.services.agent_stream_journal import AgentStreamJournal


class PostgreSQLRuntimeTests(unittest.TestCase):
    def setUp(self) -> None:
        if os.getenv("PETCARE_RUN_POSTGRES_TESTS") != "1":
            self.skipTest("Set PETCARE_RUN_POSTGRES_TESTS=1 to run PostgreSQL checks.")
        if database.repository_engine().dialect.name != "postgresql":
            self.fail("This test requires DATABASE_URL to select PostgreSQL.")

        self.household_id = f"pg-ci-{uuid4()}"
        self.api_key = f"pg-ci-key-{uuid4()}-long-enough"
        self.environment_patch = patch.dict(
            os.environ,
            {
                "PETCARE_HOUSEHOLDS_JSON": json.dumps(
                    [
                        {
                            "id": "default",
                            "name": "CI Default Household",
                            "api_key": "pg-ci-default-key-long-enough",
                        },
                        {
                            "id": self.household_id,
                            "name": "PostgreSQL Integration Household",
                            "api_key": self.api_key,
                        },
                    ]
                ),
            },
        )
        self.environment_patch.start()
        database.initialize_database()
        self.pets = PetRepository()
        self.care_events = CareEventRepository()
        self.knowledge = KnowledgeRepository()
        self.reminders = ReminderRepository()

    def tearDown(self) -> None:
        if not hasattr(self, "environment_patch"):
            return
        try:
            self._delete_test_household_data()
        finally:
            self.environment_patch.stop()

    def test_pgvector_ranks_current_embeddings_inside_the_household(self) -> None:
        with database.repository_connect() as connection:
            connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))

        source_id = f"vector-{uuid4()}"
        document = KnowledgeDocument(
            source_id=source_id,
            title="Vector integration fixture",
            source_type="owner_document",
            source_url=None,
            topic="visit",
            species="cat",
            trust_level="owner_document",
            verified_at=None,
            content="Synthetic test passage.",
            path=Path("vector-test.md"),
        )
        neighbor = KnowledgeChunk(
            chunk_id=f"{source_id}-neighbor",
            source_id=source_id,
            title=document.title,
            source_type=document.source_type,
            source_url=None,
            topic=document.topic,
            species=document.species,
            trust_level=document.trust_level,
            verified_at=None,
            heading_path=("Visit",),
            text=document.content,
        )
        orthogonal = replace(neighbor, chunk_id=f"{source_id}-orthogonal")
        foreign = replace(neighbor, chunk_id=f"{source_id}-foreign")
        self.knowledge.replace_document(
            household_id=self.household_id,
            document=document,
            chunks=[neighbor, orthogonal],
        )
        self.knowledge.replace_document(
            household_id="default", document=document, chunks=[foreign]
        )
        self.addCleanup(
            self.knowledge.delete_document, household_id="default", source_id=source_id
        )
        model = "fixture-vector-model"
        self.knowledge.store_embeddings(
            household_id=self.household_id,
            model=model,
            rows=[
                (neighbor.chunk_id, "v1", [0.8, 0.6]),
                (orthogonal.chunk_id, "v1", [0.0, 1.0]),
            ],
        )
        self.knowledge.store_embeddings(
            household_id="default",
            model=model,
            rows=[(foreign.chunk_id, "v1", [1.0, 0.0])],
        )
        digests = {chunk.chunk_id: "v1" for chunk in (neighbor, orthogonal, foreign)}
        query = {
            "household_id": self.household_id,
            "model": model,
            "query_vector": [1.0, 0.0],
            "limit": 2,
        }
        ranked = self.knowledge.pgvector_neighbors(digests=digests, **query)
        self.assertIsNotNone(ranked)
        self.assertEqual(
            [item[0] for item in ranked], [neighbor.chunk_id, orthogonal.chunk_id]
        )
        self.assertAlmostEqual(ranked[0][1], 0.8, places=6)
        self.assertAlmostEqual(ranked[1][1], 0.0, places=6)
        digests[neighbor.chunk_id] = "stale"
        self.assertIsNone(self.knowledge.pgvector_neighbors(digests=digests, **query))

    def test_stream_replay_is_scoped_in_postgresql(self) -> None:
        run_id = uuid4().hex
        own = AgentStreamJournal(self.household_id, run_id)
        own.append("token", {"text": "authorized fixture"})
        own.append("done", {"stop_reason": "model_final"})
        foreign = AgentStreamJournal("default", run_id)
        self.assertEqual(foreign.events(), [])
        self.assertEqual(own.events()[-1], (2, "done", {"stop_reason": "model_final"}))
        with database.repository_connect() as connection:
            connection.execute(
                update(AgentStreamEvent)
                .where(
                    AgentStreamEvent.household_id == self.household_id,
                    AgentStreamEvent.run_id == run_id,
                )
                .values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1))
            )
        self.assertEqual(own.events(), [])

    def test_read_task_api_rejects_foreign_and_revoked_keys_in_postgresql(self):
        from backend.app.services.read_tasks import create_read_task

        app = FastAPI()
        app.include_router(agent_routes.router, prefix="/agent")
        task = create_read_task(
            self.household_id, "household", "Synthetic scoped read."
        )
        url = f"/agent/read-tasks/{task}"
        owner = {"X-API-Key": self.api_key}
        foreign = {"X-API-Key": "pg-ci-default-key-long-enough"}
        with TestClient(app) as client:
            self.assertEqual(client.get(url, headers=owner).status_code, 200)
            self.assertEqual(client.get(url, headers=foreign).status_code, 404)
            self.assertEqual(
                client.post(f"{url}/advance", headers=foreign).status_code, 404
            )
            with database.repository_connect() as connection:
                connection.execute(
                    update(HouseholdAPIKey)
                    .where(HouseholdAPIKey.household_id == self.household_id)
                    .values(revoked_at=datetime.now(timezone.utc))
                )
            self.assertEqual(client.get(url, headers=owner).status_code, 401)
            self.assertEqual(
                client.post(f"{url}/advance", headers=owner).status_code, 401
            )

    def test_changed_knowledge_is_withheld_from_history_and_replay(self):
        knowledge = agent_routes.knowledge
        source_id = f"historical-reference-{uuid4()}"
        old_text = "Synthetic unique reference text for replay."

        def ingest(content):
            knowledge.ingest_document(
                household_id=self.household_id,
                source_id=source_id,
                title="Scoped source",
                source_type="owner_document",
                source_url=None,
                topic="care",
                species=None,
                trust_level="owner_document",
                verified_at=None,
                content=content,
            )

        ingest(old_text)
        passage = knowledge.get_source(
            household_id=self.household_id, source_id=source_id
        )["results"][0]
        run_id = uuid4().hex
        citations = [{"citation": passage["citation"]}]
        agent_routes.save_chat_history(
            run_id,
            self.household_id,
            "Search for synthetic reference.",
            {
                "reply": f"{old_text} Source: {passage['citation']}",
                "sources": citations,
                "tool_results": [("search_knowledge", {"results": [passage]})],
            },
        )
        journal = AgentStreamJournal(self.household_id, run_id)
        journal.append("token", {"text": old_text})
        journal.append("sources", {"sources": citations})
        journal.append("done", {})
        app = FastAPI()
        app.include_router(agent_routes.router, prefix="/agent")
        path = f"/agent/chat/stream/{run_id}"
        owner = {"X-API-Key": self.api_key}
        foreign = {"X-API-Key": "pg-ci-default-key-long-enough"}
        with TestClient(app) as client:
            self.assertIn(old_text, client.get(path, headers=owner).text)
            self.assertEqual(client.get(path, headers=foreign).status_code, 404)
            ingest("Synthetic replacement reference.")
            self.assertEqual(client.get(path, headers=owner).status_code, 410)
            for endpoint in ("/agent/history", "/agent/history/search?q=unique"):
                response = client.get(endpoint, headers=owner)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn(old_text, response.text)

    def test_two_visit_plan_workers_share_one_execution_lease(self) -> None:
        operation_id = uuid4()
        key_id = agent_routes.households.active_key_id(
            household_id=self.household_id, api_key=self.api_key
        )
        self.assertIsNotNone(key_id)
        agent_routes.conversations.save(
            conversation_id=str(operation_id),
            household_id=self.household_id,
            status="collecting",
            original_message="PostgreSQL plan lease fixture",
            draft={
                "kind": agent_routes.VISIT_PLAN,
                "_advance_authorized_until": (
                    datetime.now(timezone.utc) + timedelta(minutes=10)
                ).isoformat(),
                "_advance_approving_key_id": key_id,
            },
        )
        entered, release = Event(), Event()
        terminal = {"status": "SUCCESS", "steps": {"calendar": "SUCCESS"}}

        def execute(*args):
            entered.set()
            if not release.wait(5):
                raise AssertionError("The competing worker did not finish.")
            return terminal

        with (
            patch.object(
                agent_routes, "execute_visit_plan", side_effect=execute
            ) as side_effect,
            patch.object(agent_routes, "visit_plan_status", return_value=terminal),
            ThreadPoolExecutor(max_workers=2) as workers,
        ):
            owner = workers.submit(
                agent_routes.run_visit_plan, operation_id, self.household_id
            )
            try:
                self.assertTrue(entered.wait(5))
                competitor = workers.submit(
                    agent_routes.run_visit_plan, operation_id, self.household_id
                )
                with self.assertRaises(HTTPException) as intercepted:
                    competitor.result(timeout=5)
                self.assertEqual(intercepted.exception.status_code, 409)
            finally:
                release.set()
            self.assertEqual(owner.result(timeout=5), terminal)
        side_effect.assert_called_once()

    def test_repository_writes_and_concurrent_reminder_claims(self) -> None:
        pet = self.pets.create(
            household_id=self.household_id,
            name="Mochi",
            species="cat",
        )
        self.assertEqual(
            self.pets.get_by_name(household_id=self.household_id, name="mOcHi")["id"],
            pet["id"],
        )

        occurred_at = datetime(
            2026, 12, 14, 12, 30, tzinfo=timezone(timedelta(hours=8))
        )
        idempotency_key = f"pg-ci-event-{uuid4()}"
        event, inserted = self.care_events.create(
            household_id=self.household_id,
            pet_id=pet["id"],
            pet_name="Mochi",
            event_type="feeding",
            occurred_at=occurred_at,
            description="A PostgreSQL integration feeding record.",
            quantity="one pouch",
            idempotency_key=idempotency_key,
        )
        self.assertTrue(inserted)
        duplicate, inserted = self.care_events.create(
            household_id=self.household_id,
            pet_id=pet["id"],
            pet_name="Mochi",
            event_type="feeding",
            occurred_at=occurred_at,
            description="Retry of the same PostgreSQL integration record.",
            quantity="one pouch",
            idempotency_key=idempotency_key,
        )
        self.assertFalse(inserted)
        self.assertEqual(duplicate["id"], event["id"])
        events = self.care_events.list(
            household_id=self.household_id,
            pet_name="mochi",
            event_type="feeding",
            occurred_after=occurred_at - timedelta(minutes=1),
            occurred_before=occurred_at + timedelta(minutes=1),
            limit=5,
            offset=0,
        )
        self.assertEqual([row["id"] for row in events], [event["id"]])

        document = KnowledgeDocument(
            source_id="pg-ci-source",
            title="PostgreSQL integration source",
            source_type="owner_document",
            source_url=None,
            topic="visit",
            species="cat",
            trust_level="owner_document",
            verified_at=None,
            content="A PostgreSQL-only test source.",
            path=Path("pg-ci-source.md"),
        )
        chunk = KnowledgeChunk(
            chunk_id="pg-ci-chunk",
            source_id=document.source_id,
            title=document.title,
            source_type=document.source_type,
            source_url=document.source_url,
            topic=document.topic,
            species=document.species,
            trust_level=document.trust_level,
            verified_at=document.verified_at,
            heading_path=("Visit",),
            text="A PostgreSQL-only test passage.",
        )
        self.knowledge.replace_document(
            household_id=self.household_id,
            document=document,
            chunks=[chunk],
        )
        self.assertEqual(
            [
                item.chunk_id
                for item in self.knowledge.list_chunks(household_id=self.household_id)
            ],
            [chunk.chunk_id],
        )

        due_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        reminder_ids = {
            self.reminders.create(
                household_id=self.household_id,
                pet_id=pet["id"],
                pet_name="Mochi",
                title=f"Concurrent claim {index}",
                due_at=due_at,
            )["id"]
            for index in range(2)
        }
        claim_time = datetime.now(timezone.utc)
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(
                executor.map(
                    lambda _: self.reminders.claim_due(now=claim_time, limit=1),
                    range(2),
                )
            )
        claimed_ids = [row["id"] for batch in results for row in batch]
        self.assertEqual(set(claimed_ids), reminder_ids)
        self.assertEqual(len(claimed_ids), len(set(claimed_ids)))

    def test_two_workers_claim_a_single_due_reminder_only_once(self) -> None:
        pet = self.pets.create(
            household_id=self.household_id,
            name="Concurrent worker test pet",
            species="cat",
        )
        reminder = self.reminders.create(
            household_id=self.household_id,
            pet_id=pet["id"],
            pet_name=pet["name"],
            title="Single delivery under concurrent workers",
            due_at=datetime.now(timezone.utc) - timedelta(minutes=1),
        )
        claim_time = datetime.now(timezone.utc)
        start_together = Barrier(2)

        def claim_as_worker(_: int) -> list[dict]:
            start_together.wait(timeout=5)
            return self.reminders.claim_due(now=claim_time, limit=1)

        with ThreadPoolExecutor(max_workers=2) as executor:
            worker_claims = list(executor.map(claim_as_worker, range(2)))

        claimed_ids = [row["id"] for batch in worker_claims for row in batch]
        self.assertEqual(claimed_ids, [reminder["id"]])
        self.assertEqual(claimed_ids.count(reminder["id"]), 1)

    def test_concurrent_process_initialization_keeps_one_household_api_key(
        self,
    ) -> None:
        engine = database.repository_engine()
        with engine.begin() as connection:
            connection.execute(
                delete(HouseholdAPIKey).where(
                    HouseholdAPIKey.household_id == self.household_id
                )
            )

        start_together = Barrier(2)

        def initialize_as_process(_: int) -> None:
            start_together.wait(timeout=5)
            database.initialize_database()

        with ThreadPoolExecutor(max_workers=2) as executor:
            list(executor.map(initialize_as_process, range(2)))

        with engine.connect() as connection:
            active_keys = connection.execute(
                select(HouseholdAPIKey.id).where(
                    HouseholdAPIKey.household_id == self.household_id,
                    HouseholdAPIKey.revoked_at.is_(None),
                )
            ).all()
        self.assertEqual(len(active_keys), 1)

    def test_initialization_reactivates_matching_revoked_api_key(self) -> None:
        engine = database.repository_engine()
        with engine.begin() as connection:
            connection.execute(
                update(HouseholdAPIKey)
                .where(HouseholdAPIKey.household_id == self.household_id)
                .values(revoked_at=datetime.now(timezone.utc))
            )
            revoked_key_id = connection.execute(
                select(HouseholdAPIKey.id).where(
                    HouseholdAPIKey.household_id == self.household_id
                )
            ).scalar_one()

        database.initialize_database()

        with engine.connect() as connection:
            active_keys = (
                connection.execute(
                    select(HouseholdAPIKey.id).where(
                        HouseholdAPIKey.household_id == self.household_id,
                        HouseholdAPIKey.revoked_at.is_(None),
                    )
                )
                .scalars()
                .all()
            )
        self.assertEqual(active_keys, [revoked_key_id])

    def test_langgraph_checkpoint_round_trip_uses_postgresql_upserts(self) -> None:
        saver = SQLAlchemyCheckpointSaver(household_id=self.household_id)
        thread_id = f"pg-checkpoint-{uuid4()}"
        checkpoint = {
            "v": 4,
            "ts": datetime.now(timezone.utc).isoformat(),
            "id": "1f000000-0000-7000-8000-000000000099",
            "channel_values": {"status": "paused"},
            "channel_versions": {"status": 1},
            "versions_seen": {"__input__": {}},
        }

        saved = saver.put(
            {"configurable": {"thread_id": thread_id}},
            checkpoint,
            {"source": "loop", "step": 1},
            {},
        )
        saver.put_writes(saved, [("status", "paused")], "task-1")
        saver.mark_thread(thread_id, "paused")
        restored = saver.get_tuple({"configurable": {"thread_id": thread_id}})

        self.assertIsNotNone(restored)
        self.assertEqual(restored.checkpoint, checkpoint)
        self.assertEqual(restored.pending_writes, [("task-1", "status", "paused")])
        self.assertEqual(saver.thread_status(thread_id), "paused")

        saver.delete_thread(thread_id)
        self.assertIsNone(saver.get_tuple({"configurable": {"thread_id": thread_id}}))
        self.assertIsNone(saver.thread_status(thread_id))

    def test_rollback_preserves_newer_read_checkpoint_without_reexecution(self):
        calls = 0

        async def model(messages, tool_choice):
            nonlocal calls
            calls += 1
            return {"role": "assistant", "content": "Synthetic read complete."}

        async def no_tools(*args):
            self.fail("A stored receipt must not dispatch a tool.")

        def runtime():
            return SpecialistExecutionGraph(
                react_graph=BoundedReActGraph(
                    call_model=model,
                    execute_tools=no_tools,
                    finalize=lambda message, tools, outputs: {
                        "reply": message["content"]
                    },
                    initial_tool_choice="auto",
                    max_tool_calls=3,
                ),
                specialist="records",
                checkpointer=SQLAlchemyCheckpointSaver(household_id=self.household_id),
                durability="sync",
            )

        async def rehearse():
            thread_id = f"rollback-{uuid4()}"
            state = {
                "messages": [{"role": "user", "content": "Synthetic read."}],
                "recovery_contract": "new-release",
            }
            current = await runtime().ainvoke(state, thread_id=thread_id, recover=True)
            self.assertEqual(calls, 1)
            with self.assertRaises(IncompatibleReadCheckpoint):
                await runtime().ainvoke(
                    {**state, "recovery_contract": "prior-release"},
                    thread_id=thread_id,
                    recover=True,
                )
            restored = await runtime().ainvoke(state, thread_id=thread_id, recover=True)
            self.assertEqual(restored["final_result"], current["final_result"])
            self.assertEqual(calls, 1)

        asyncio.run(rehearse())

    def _delete_test_household_data(self) -> None:
        engine = database.repository_engine()
        with engine.begin() as connection:
            reminder_ids = select(Reminder.id).where(
                Reminder.household_id == self.household_id
            )
            connection.execute(
                delete(ReminderDeliveryHistory).where(
                    ReminderDeliveryHistory.reminder_id.in_(reminder_ids)
                )
            )
            for model in (
                AgentGraphWrite,
                AgentGraphCheckpoint,
                AgentGraphThread,
                ToolCallRecord,
                AgentConversation,
                AgentReadTask,
                AgentStreamEvent,
                PushSubscription,
                Reminder,
                CareEvent,
                KnowledgeChunkRow,
                KnowledgeDocumentRow,
                Pet,
                HouseholdAPIKey,
            ):
                connection.execute(
                    delete(model).where(model.household_id == self.household_id)
                )
            connection.execute(
                delete(Household).where(Household.id == self.household_id)
            )


if __name__ == "__main__":
    unittest.main()
