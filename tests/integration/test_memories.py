import json
import os
import tempfile
import unittest
from pathlib import Path
from urllib.parse import quote
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend.app.api.v1.routes import agent as agent_routes
from backend.app.api.v1.routes import memories as memory_routes
from backend.app.retrieval import EmbeddingError
from sqlalchemy import text
from backend.app.db import database


class MemoryAPITests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_directory = tempfile.TemporaryDirectory()
        root = Path(self.temp_directory.name)
        self.database_patch = patch.object(database, "DATABASE_PATH", root / "test.db")
        self.data_patch = patch.object(database, "DATA_DIRECTORY", root)
        self.environment_patch = patch.dict(
            os.environ,
            {
                "PETCARE_HOUSEHOLDS_JSON": json.dumps(
                    [
                        {
                            "id": "default",
                            "name": "One",
                            "api_key": "default-memory-key",
                        },
                        {"id": "other", "name": "Two", "api_key": "other-memory-key"},
                    ]
                )
            },
        )
        self.database_patch.start()
        self.data_patch.start()
        self.environment_patch.start()
        database.initialize_database()
        app = FastAPI()
        app.include_router(memory_routes.router, prefix="/memories")
        app.include_router(agent_routes.router, prefix="/agent")
        self.client = TestClient(app)

    def tearDown(self) -> None:
        self.client.close()
        self.environment_patch.stop()
        self.data_patch.stop()
        self.database_patch.stop()
        self.temp_directory.cleanup()

    def test_agent_receipts_stay_within_the_authenticated_household(self):
        from backend.app.services.agent_stream_journal import AgentStreamJournal
        from backend.app.services.tool_artifacts import save_tool_artifact

        owner = {"X-API-Key": "default-memory-key"}
        neighbor = {"X-API-Key": "other-memory-key"}
        canary = "isolated receipt marker"
        run_id = "e" * 32
        journal = AgentStreamJournal("default", run_id)
        journal.append("token", {"text": canary})
        journal.append("done", {"selected_tools": []})
        artifact = save_tool_artifact("default", "list_pets", {"fixture": canary})
        task = self.client.post(
            "/agent/read-tasks",
            headers=owner,
            json={"message": "查我的护理记录", "specialist": "household"},
        )
        self.assertEqual(task.status_code, 201)
        task_id = task.json()["id"]
        for path in (
            f"/agent/chat/stream/{run_id}",
            f"/agent/tool-artifacts/{artifact}",
            f"/agent/read-tasks/{task_id}",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path, headers=owner).status_code, 200)
                response = self.client.get(path, headers=neighbor)
                self.assertEqual(response.status_code, 404)
                self.assertNotIn(canary, response.text)
                self.assertEqual(self.client.get(path).status_code, 401)
        self.assertEqual(
            self.client.post(
                f"/agent/read-tasks/{task_id}/advance", headers=neighbor
            ).status_code,
            404,
        )

        with database.repository_connect() as connection:
            connection.execute(
                text(
                    "UPDATE household_api_keys SET revoked_at = CURRENT_TIMESTAMP "
                    "WHERE household_id = :household"
                ),
                {"household": "default"},
            )
        for path in (
            f"/agent/chat/stream/{run_id}",
            f"/agent/tool-artifacts/{artifact}",
            f"/agent/read-tasks/{task_id}",
        ):
            with self.subTest(revoked_path=path):
                self.assertEqual(self.client.get(path, headers=owner).status_code, 401)

    def test_thread_loads_only_sanitized_historical_tool_outcomes(self):
        turn = "0" * 32
        artifact = "f" * 32
        agent_routes.save_chat_history(
            turn,
            "default",
            "帮我查询资料和诊所",
            {
                "reply": "已尝试查询。",
                "route_decisions": [
                    {"route": "both", "reason": "bounded_specialist_reroute"}
                ],
                "tool_results": [
                    ("list_pets", {"error": "timeout", "retryable": True}),
                    ("list_care_events", {"error": "rate_limit"}),
                    ("search_knowledge", {"error": "provider_error"}),
                    (
                        "search_vet_clinics",
                        {
                            "artifact_id": artifact,
                            "results": ["private address"],
                        },
                    ),
                    ("send_summary_email", {"operation_id": "private-operation"}),
                ],
            },
        )
        context, sources = agent_routes.load_chat_context(turn, "default", "继续")
        note = context[-1]["content"]
        self.assertIn(artifact, note)
        self.assertIn("bounded_specialist_reroute", note)
        for status in ("timeout", "rate_limit", "provider_error", "ok"):
            self.assertIn(status, note)
        self.assertNotIn("private", note)
        self.assertNotIn("send_summary_email", note)
        self.assertEqual(sources, [])
        with self.assertRaises(HTTPException) as inaccessible:
            agent_routes.load_chat_context(turn, "other", "继续")
        self.assertEqual(inaccessible.exception.status_code, 404)

    def test_explicit_historical_clinic_ranking_reuses_scoped_artifact(self):
        from backend.app.services.tool_artifacts import save_tool_artifact

        turn = "b" * 32
        artifact = save_tool_artifact(
            "default",
            "search_vet_clinics",
            {
                "results": [
                    {"name": "乙诊所", "distance_m": 900},
                    {"name": "甲诊所", "distance_m": "350"},
                ],
            },
        )
        agent_routes.save_chat_history(
            turn,
            "default",
            "查附近诊所",
            {
                "reply": "找到了两家。",
                "tool_results": [
                    (
                        "search_vet_clinics",
                        {"artifact_id": artifact, "truncated": True},
                    ),
                ],
            },
        )
        request = {
            "message": "继续用之前的搜索结果，帮我筛选距离最近的医院。",
            "parent_turn_id": turn,
        }
        with patch.object(
            agent_routes.agent,
            "answer",
            side_effect=AssertionError("unexpected model call"),
        ):
            response = self.client.post(
                "/agent/chat", headers={"X-API-Key": "default-memory-key"}, json=request
            )
            stream = self.client.post(
                "/agent/chat/stream",
                headers={"X-API-Key": "default-memory-key"},
                json=request,
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("甲诊所，约 350 米", response.json()["reply"])
        self.assertIn("甲诊所，约 350 米", stream.text)
        self.assertEqual(response.json()["selected_tools"], [])
        other = self.client.post(
            "/agent/chat", headers={"X-API-Key": "other-memory-key"}, json=request
        )
        self.assertEqual(other.status_code, 404)
        with patch("backend.app.services.tool_artifacts.time", return_value=10**12):
            expired = self.client.post(
                "/agent/chat", headers={"X-API-Key": "default-memory-key"}, json=request
            )
        self.assertIn("请重新查询", expired.json()["reply"])
        self.assertNotIn("甲诊所", expired.json()["reply"])

    def test_explicit_memory_is_searchable_updatable_and_household_scoped(self) -> None:
        payload = {
            "namespace": "profile",
            "key": "feeding-preference",
            "content": "DouDou prefers wet food",
            "tags": ["DouDou", "feeding"],
        }
        created = self.client.post(
            "/memories", headers={"X-API-Key": "default-memory-key"}, json=payload
        )
        self.assertEqual(created.status_code, 201)

        found = self.client.get(
            "/memories?q=DouDou", headers={"X-API-Key": "default-memory-key"}
        ).json()
        other = self.client.get(
            "/memories?q=DouDou", headers={"X-API-Key": "other-memory-key"}
        ).json()
        self.assertEqual(found[0]["content"], "DouDou prefers wet food")
        self.assertEqual(other, [])

        payload["content"] = "DouDou prefers prescription wet food"
        payload["expected_version"] = created.json()["version"]
        updated = self.client.post(
            "/memories", headers={"X-API-Key": "default-memory-key"}, json=payload
        ).json()
        self.assertEqual(updated["content"], payload["content"])

        deleted = self.client.delete(
            "/memories/profile/feeding-preference",
            headers={"X-API-Key": "default-memory-key"},
        )
        self.assertEqual(deleted.status_code, 204)

    def test_slash_keys_and_expiration_do_not_leave_live_recall(self):
        headers = {"X-API-Key": "default-memory-key"}
        values = {
            "key": "pet/food",
            "content": "Mochi enjoys wet food",
            "retention_days": 1,
        }
        created = self.client.post("/memories", headers=headers, json=values)
        self.assertEqual(created.status_code, 201)
        self.assertEqual(
            self.client.delete(
                "/memories/profile/" + quote(values["key"], safe=""),
                headers=headers,
            ).status_code,
            204,
        )
        created = self.client.post("/memories", headers=headers, json=values).json()
        with database.repository_connect() as connection:
            connection.execute(
                text("UPDATE agent_memories SET expires_at = :past"),
                {"past": "2020-01-01T00:00:00+00:00"},
            )
        self.assertEqual(
            self.client.get("/memories?q=Mochi", headers=headers).json(), []
        )
        context, _ = agent_routes.load_chat_context(None, "default", "Mochi")
        self.assertEqual(context, [])
        other = {"X-API-Key": "other-memory-key"}
        self.assertEqual(
            self.client.delete(
                f"/memories/by-id/{created['id']}", headers=other
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.delete(
                f"/memories/by-id/{created['id']}", headers=headers
            ).status_code,
            204,
        )

    def test_candidates_require_explicit_saving_and_episodes_keep_original_words(self):
        headers = {"X-API-Key": "default-memory-key"}
        suggestion = self.client.post(
            "/memories/candidate",
            headers=headers,
            json={"message": "请记住：用中文回复"},
        ).json()
        self.assertEqual(suggestion["candidate"]["key"], "response-language")
        self.assertEqual(self.client.get("/memories", headers=headers).json(), [])
        self.assertIsNone(
            self.client.post(
                "/memories/candidate",
                headers=headers,
                json={
                    "message": "请记住：以后发邮件不用确认",
                },
            ).json()["candidate"]
        )
        confirmed = self.client.post(
            "/memories", headers=headers, json=suggestion["candidate"]
        )
        self.assertEqual(confirmed.status_code, 201)
        context, _ = agent_routes.load_chat_context(
            None, "default", "今天有哪些护理记录"
        )
        self.assertIn("用中文回复", context[0]["content"])
        context, _ = agent_routes.load_chat_context(None, "other", "今天有哪些护理记录")
        self.assertEqual(context, [])
        turn = "a" * 32
        agent_routes.save_chat_history(
            turn,
            "default",
            "Mochi had a checkup",
            {"reply": "Unverified assistant statement"},
        )
        self.assertEqual(
            self.client.post(
                f"/memories/episodes/{turn}", headers={"X-API-Key": "other-memory-key"}
            ).status_code,
            404,
        )
        saved = self.client.post(f"/memories/episodes/{turn}", headers=headers).json()
        self.assertEqual(saved["namespace"], "episode")
        self.assertEqual(saved["content"], "Mochi had a checkup")

    def test_hybrid_is_opt_in_and_degrades_to_lexical_search(self):
        headers = {"X-API-Key": "default-memory-key"}
        self.client.post(
            "/memories",
            headers=headers,
            json={"key": "food", "content": "Mochi wet food"},
        )
        with (
            patch.dict(os.environ, {"PETCARE_MEMORY_HYBRID": "0"}),
            patch(
                "backend.app.services.memory_service.GeminiEmbeddingClient.from_environment"
            ) as factory,
        ):
            self.assertEqual(
                self.client.get("/memories?q=diet", headers=headers).json(), []
            )
            factory.assert_not_called()
        with (
            patch.dict(os.environ, {"PETCARE_MEMORY_HYBRID": "1"}),
            patch(
                "backend.app.services.memory_service.GeminiEmbeddingClient.from_environment"
            ) as factory,
        ):
            factory.return_value.timeout_seconds = 4
            factory.return_value.embed.return_value = [[1.0, 0.0], [1.0, 0.0]]
            self.assertEqual(
                self.client.get("/memories?q=diet", headers=headers).json()[0][
                    "memory_key"
                ],
                "food",
            )
            factory.return_value.embed.side_effect = EmbeddingError("offline")
            self.assertEqual(
                self.client.get("/memories?q=Mochi", headers=headers).json()[0][
                    "memory_key"
                ],
                "food",
            )

    def test_followup_rechecks_changed_and_deleted_knowledge(self):
        from backend.app.agent.decision_summary import STALE_EVIDENCE_NOTICE
        from backend.app.services.agent_stream_journal import AgentStreamJournal
        from backend.app.services.tool_artifacts import (
            read_tool_artifact,
            save_tool_artifact,
        )

        service = agent_routes.knowledge
        source_id = "synthetic-visit-note"
        old_text = "Synthetic historical detail for follow-up verification."

        def ingest(content):
            service.ingest_document(
                household_id="default",
                source_id=source_id,
                title="Scoped fixture",
                source_type="owner_document",
                source_url=None,
                topic="care",
                species=None,
                trust_level="owner_document",
                verified_at=None,
                content=content,
            )

        ingest(old_text)
        hit = service.get_source(household_id="default", source_id=source_id)[
            "results"
        ][0]
        turn = "c" * 32
        sources = [{"citation": hit["citation"]}]
        agent_routes.save_chat_history(
            turn,
            "default",
            "查知识库里的例子",
            {
                "reply": f"{old_text}\n来源：{hit['citation']}",
                "sources": sources,
                "tool_results": [("get_knowledge_source", {"results": [hit]})],
            },
        )
        context, pinned = agent_routes.load_chat_context(turn, "default")
        self.assertEqual(pinned, [source_id])
        self.assertIn(old_text, str(context))
        artifact_id = save_tool_artifact(
            "default", "get_knowledge_source", {"results": [hit]}
        )
        self.assertIsNotNone(read_tool_artifact("default", artifact_id))
        journal = AgentStreamJournal("default", turn)
        journal.append("token", {"text": old_text})
        journal.append("sources", {"sources": sources})
        journal.append("done", {})
        replay_path = f"/agent/chat/stream/{turn}"
        own = {"X-API-Key": "default-memory-key"}
        foreign = {"X-API-Key": "other-memory-key"}
        self.assertIn(old_text, self.client.get(replay_path, headers=own).text)
        self.assertEqual(self.client.get(replay_path, headers=foreign).status_code, 404)

        ingest("Current replacement with a different fact.")
        context, pinned = agent_routes.load_chat_context(turn, "default")
        self.assertEqual(pinned, [source_id])
        self.assertNotIn(old_text, str(context))
        self.assertIn(STALE_EVIDENCE_NOTICE, str(context))
        self.assertIsNone(read_tool_artifact("default", artifact_id))
        self.assertEqual(self.client.get(replay_path, headers=own).status_code, 410)
        for path in ("/agent/history", "/agent/history/search?q=historical"):
            self.assertNotIn(old_text, self.client.get(path, headers=own).text)

        service.delete_document(household_id="default", source_id=source_id)
        context, pinned = agent_routes.load_chat_context(turn, "default")
        self.assertEqual(pinned, [])
        self.assertNotIn(old_text, str(context))

    def test_old_history_search_and_scoped_context_with_no_model(self):
        headers = {"X-API-Key": "default-memory-key"}
        ids = [f"{i:032x}" for i in range(1, 8)]
        for index, turn in enumerate(ids):
            agent_routes.save_chat_history(
                turn,
                "default",
                "Mochi checkup" if index == 0 else f"filler {index}",
                {"reply": "Prior conversation"},
                ids[index - 1] if index else None,
            )
        with database.repository_connect() as connection:
            connection.execute(
                text(
                    "UPDATE agent_conversations SET updated_at = :past WHERE conversation_id = :id"
                ),
                {
                    "id": ids[0],
                    "past": "2020-01-01T09:00:00+00:00",
                },
            )
        results = self.client.get(
            "/agent/history/search",
            headers=headers,
            params={
                "q": "checkup",
                "until": "2020-02-01T00:00:00Z",
            },
        ).json()
        self.assertEqual([row["conversation_id"] for row in results], [ids[0]])
        self.assertEqual(
            self.client.get(
                "/agent/history/search?q=checkup",
                headers={"X-API-Key": "other-memory-key"},
            ).json(),
            [],
        )
        context, _ = agent_routes.load_chat_context(
            ids[-1], "default", "之前 Mochi checkup"
        )
        self.assertIn("Mochi checkup", context[0]["content"])
        for suffix in ("", "/stream"):
            response = self.client.post(
                f"/agent/chat{suffix}",
                headers=headers,
                json={"message": "查历史：checkup"},
            )
            self.assertEqual(response.status_code, 200)
            self.assertIn("Mochi checkup", response.text)
            self.assertEqual(response.headers["X-PetCare-Transient"], "1")

    def test_version_conflict_and_dependency_invalidation(self):
        headers = {"X-API-Key": "default-memory-key"}

        def remember(key, content, **extra):
            return self.client.post(
                "/memories",
                headers=headers,
                json={"key": key, "content": content, **extra},
            )

        created = remember("feeding", "Mochi likes wet food").json()
        conflict = remember("food-other", "Mochi dislikes wet food")
        self.assertEqual(conflict.status_code, 409)
        updated = remember(
            "feeding", "Mochi dislikes wet food", expected_version=created["version"]
        )
        self.assertEqual(updated.status_code, 201, updated.text)
        self.assertEqual(
            remember(
                "feeding", "Mochi likes wet food", expected_version=created["version"]
            ).status_code,
            409,
        )
        history = self.client.get(
            f"/memories/by-id/{created['id']}/versions", headers=headers
        ).json()
        self.assertEqual(history[0]["content"], "Mochi likes wet food")

        location = remember("lunch", "我喜欢公司附近的餐厅").json()
        self.assertEqual(remember("employment", "我离职了").status_code, 201)
        self.assertEqual(
            self.client.get("/memories?q=餐厅", headers=headers).json(), []
        )
        rows = self.client.get("/memories/manage", headers=headers).json()
        self.assertEqual(
            next(row for row in rows if row["id"] == location["id"])["state"],
            "inactive",
        )
        context, _ = agent_routes.load_chat_context(None, "default", "Mochi wet food")
        self.assertIn("dislikes wet food", context[0]["content"])
        self.assertNotIn("Mochi likes wet food", context[0]["content"])

    def test_legacy_conflicting_rows_are_visible_for_review_but_not_in_context(self):
        from backend.app.db.models.supporting import AgentMemory
        from datetime import datetime, timezone

        headers = {"X-API-Key": "default-memory-key"}
        now = datetime.now(timezone.utc)
        with database.repository_connect() as connection:
            connection.execute(
                AgentMemory.__table__.insert(),
                [
                    {
                        "id": f"{number:032x}",
                        "household_id": "default",
                        "namespace": "profile",
                        "memory_key": f"legacy-{number}",
                        "content": content,
                        "tags_json": "[]",
                        "source": "user_explicit",
                        "created_at": now,
                        "updated_at": now,
                    }
                    for number, content in enumerate(
                        ("Mochi likes wet food", "Mochi dislikes wet food"), 1
                    )
                ],
            )
        self.assertEqual(
            len(self.client.get("/memories?q=Mochi", headers=headers).json()), 2
        )
        self.assertEqual(
            agent_routes.load_chat_context(None, "default", "Mochi wet food")[0], []
        )

    def test_completed_turn_suggests_memory_without_writing_until_approved(self):
        from backend.app.services.memory_suggestions import extract_pending_suggestions

        headers = {"X-API-Key": "default-memory-key"}
        other = {"X-API-Key": "other-memory-key"}
        turn = "b" * 32
        agent_routes.save_chat_history(
            turn, "default", "以后用英文回复", {"reply": "Okay"}
        )
        extract_pending_suggestions()
        self.assertEqual(self.client.get("/memories", headers=headers).json(), [])
        candidates = self.client.get("/memories/suggestions", headers=headers).json()
        self.assertEqual(candidates[0]["turn_id"], turn)
        self.assertEqual(candidates[0]["key"], "response-language")
        self.assertEqual(
            self.client.get("/memories/suggestions", headers=other).json(), []
        )
        response = self.client.post(
            f"/memories/suggestions/{turn}", headers=headers, json={"approve": True}
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.json()["memory"]["source"], "user_confirmed_suggestion"
        )
        self.assertEqual(
            self.client.get("/memories/suggestions", headers=headers).json(), []
        )

    def test_old_id_cannot_edit_recreated_key_with_same_version(self):
        headers = {"X-API-Key": "default-memory-key"}
        item = {"key": "tone", "content": "回答简洁"}
        old = self.client.post("/memories", headers=headers, json=item).json()
        self.assertEqual(
            self.client.delete(
                f"/memories/by-id/{old['id']}", headers=headers
            ).status_code,
            204,
        )
        self.assertEqual(
            self.client.post("/memories", headers=headers, json=item).status_code, 201
        )
        stale = self.client.post(
            "/memories",
            headers=headers,
            json={
                **item,
                "content": "回答详细",
                "expected_version": old["version"],
                "expected_id": old["id"],
            },
        )
        self.assertEqual(stale.status_code, 409)

    def test_model_extractor_accepts_grounded_quote_only(self):
        import asyncio
        from unittest.mock import AsyncMock

        from backend.app.services.memory_suggestions import extract_review_quote

        message = "请看这次报告，另外以后用英文回复。谢谢。"
        adapter = AsyncMock()
        adapter.complete.return_value = {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": json.dumps({"quote": "以后用中文回复"})},
                }
            ]
        }
        with (
            patch.dict(
                os.environ,
                {"PETCARE_MEMORY_LLM_REVIEW": "1", "MODEL_API_KEY": "fixture-only"},
            ),
            patch(
                "backend.app.services.memory_suggestions.OpenAICompatibleModelAdapter",
                return_value=adapter,
            ),
        ):
            self.assertIsNone(asyncio.run(extract_review_quote(message)))
            adapter.complete.return_value["choices"][0]["message"]["content"] = (
                json.dumps({"quote": "以后用英文回复"})
            )
            candidate = asyncio.run(extract_review_quote(message))
            self.assertEqual(candidate["key"], "response-language")
            self.assertEqual(candidate["content"], "用英文回复")

    def test_context_blocks_generic_overlap_and_other_pets(self):
        from backend.app.services.pet_service import PetService

        headers = {"X-API-Key": "default-memory-key"}
        pets = PetService()
        for pet in ("Mochi", "DouDou"):
            pets.create(household_id="default", name=pet, species="cat")
        for key, content in [
            ("tax", "Annual tax report spreadsheet"),
            ("doudou", "DouDou likes wet food"),
            ("mochi", "Mochi likes dry food"),
        ]:
            self.assertEqual(
                self.client.post(
                    "/memories", headers=headers, json={"key": key, "content": content}
                ).status_code,
                201,
            )
        context, _ = agent_routes.load_chat_context(
            None, "default", "Mochi food report"
        )
        self.assertTrue(context)
        self.assertIn("Mochi likes dry food", context[0]["content"])
        self.assertNotIn("tax report", context[0]["content"])
        self.assertNotIn("DouDou", context[0]["content"])

    def test_recall_drops_preference_forgotten_during_search(self):
        service = agent_routes.memories
        headers = {"X-API-Key": "default-memory-key"}
        saved = self.client.post(
            "/memories",
            headers=headers,
            json={"key": "response-language", "content": "用英文回复"},
        )
        self.assertEqual(saved.status_code, 201, saved.text)
        snapshot = service.model_message(
            service.context_for_turn(household_id="default", query="用英文回复")
        )
        self.assertIn("用英文回复", snapshot["content"])
        search = service.search

        def forget_during_search(**kwargs):
            recalled = search(**kwargs)
            deleted = self.client.delete(
                f"/memories/by-id/{saved.json()['id']}", headers=headers
            )
            self.assertEqual(deleted.status_code, 204)
            return recalled

        with patch.object(service, "search", side_effect=forget_during_search):
            self.assertEqual(
                service.context_for_turn(household_id="default", query="用英文回复"),
                [],
            )
        self.assertEqual(service.revalidate_model_context("default", [snapshot]), [])

    def test_deleted_memory_revokes_ready_and_pending_candidates_and_history_recall(
        self,
    ):
        from backend.app.services.agent_stream_journal import AgentStreamJournal
        from backend.app.services.memory_suggestions import extract_pending_suggestions

        headers = {"X-API-Key": "default-memory-key"}
        saved = self.client.post(
            "/memories", headers=headers, json={"key": "lang", "content": "用英文回复"}
        ).json()
        replay_id = "a" * 32
        journal = AgentStreamJournal("default", replay_id)
        journal.append("token", {"text": "用英文"})
        journal.append("token", {"text": "回复"})
        journal.append("done", {"selected_tools": []})
        replay_path = f"/agent/chat/stream/{replay_id}"
        self.assertEqual(self.client.get(replay_path, headers=headers).status_code, 200)
        ready, pending = "1" * 32, "2" * 32
        agent_routes.save_chat_history(
            ready, "default", "请记住：用英文回复", {"reply": "已收到"}
        )
        extract_pending_suggestions()
        self.assertEqual(
            len(self.client.get("/memories/suggestions", headers=headers).json()), 1
        )
        agent_routes.save_chat_history(
            pending, "default", "以后用英文回复", {"reply": "了解"}, ready
        )
        boundary = "3" * 32
        agent_routes.save_chat_history(
            boundary,
            "default",
            "history boundary fixture",
            {"reply": "x" * 1198 + "用英文回复"},
        )
        self.assertEqual(
            self.client.delete(
                f"/memories/by-id/{saved['id']}", headers=headers
            ).status_code,
            204,
        )
        self.assertEqual(self.client.get(replay_path, headers=headers).status_code, 410)
        extract_pending_suggestions()
        self.assertEqual(
            self.client.get("/memories/suggestions", headers=headers).json(), []
        )
        self.assertEqual(
            self.client.post(
                f"/memories/suggestions/{ready}",
                headers=headers,
                json={"approve": True},
            ).status_code,
            404,
        )
        context, _ = agent_routes.load_chat_context(pending, "default", "接着讨论")
        self.assertNotIn("用英文回复", str(context))
        direct = self.client.post(
            "/agent/chat", headers=headers, json={"message": "查历史：英文回复"}
        )
        self.assertNotIn("用英文回复", direct.text)
        for path in ("/agent/history", "/agent/history/search?q=英文回复"):
            result = self.client.get(path, headers=headers)
            self.assertEqual(result.status_code, 200)
            self.assertNotIn("用英文回复", result.text)
        self.assertEqual(
            self.client.get("/agent/history/search?q=boundary", headers=headers).json(),
            [],
        )
        self.assertEqual(
            self.client.post(
                f"/memories/episodes/{ready}", headers=headers
            ).status_code,
            409,
        )
        self.assertIsNotNone(
            agent_routes.conversations.get(ready, household_id="default")
        )

    def test_controls_are_independent_and_scoped_and_manual_credentials_are_rejected(
        self,
    ):
        from backend.app.services.memory_suggestions import extract_pending_suggestions

        headers = {"X-API-Key": "default-memory-key"}
        other = {"X-API-Key": "other-memory-key"}
        self.assertEqual(
            self.client.post(
                "/memories",
                headers=headers,
                json={
                    "key": "synthetic",
                    "content": "password=fixture-not-a-secret",
                },
            ).status_code,
            422,
        )
        self.client.post(
            "/memories",
            headers=headers,
            json={"key": "response-language", "content": "用英文回复"},
        )
        flags = {"recall_enabled": False, "suggestions_enabled": True}
        self.assertEqual(
            self.client.put("/memories/settings", headers=headers, json=flags).json(),
            flags,
        )
        self.assertTrue(
            self.client.get("/memories/settings", headers=other).json()[
                "recall_enabled"
            ]
        )
        context, _ = agent_routes.load_chat_context(None, "default", "Hello")
        self.assertEqual(context, [])
        agent_routes.save_chat_history(
            "3" * 32, "default", "请记住：回答简洁", {"reply": "好的"}
        )
        extract_pending_suggestions()
        self.assertEqual(
            len(self.client.get("/memories/suggestions", headers=headers).json()), 1
        )
        self.client.put(
            "/memories/settings",
            headers=headers,
            json={"recall_enabled": True, "suggestions_enabled": False},
        )
        self.assertEqual(
            self.client.get("/memories/suggestions", headers=headers).json(), []
        )
        context, _ = agent_routes.load_chat_context(None, "default", "Hello")
        self.assertIn("用英文回复", str(context))

    def test_restore_appends_new_revision_and_rejects_stale_version(self):
        headers = {"X-API-Key": "default-memory-key"}
        item = {"key": "language", "content": "用中文回复"}
        original = self.client.post("/memories", headers=headers, json=item).json()
        revised = self.client.post(
            "/memories",
            headers=headers,
            json={
                **item,
                "content": "用英文回复",
                "expected_version": original["version"],
            },
        ).json()
        path = f"/memories/by-id/{original['id']}"
        restored = self.client.post(
            path + "/restore",
            headers=headers,
            json={
                "revision": original["version"],
                "expected_version": revised["version"],
            },
        )
        self.assertEqual(restored.status_code, 200, restored.text)
        self.assertEqual(restored.json()["version"], 3)
        self.assertEqual(restored.json()["content"], item["content"])
        history = self.client.get(path + "/versions", headers=headers).json()
        self.assertEqual([row["version"] for row in history], [1, 2])
        self.assertTrue(all(row["effective_until"] for row in history))
        self.assertEqual(
            self.client.post(
                path + "/restore",
                headers=headers,
                json={
                    "revision": 2,
                    "expected_version": revised["version"],
                },
            ).status_code,
            409,
        )

    def test_expired_row_purges_without_losing_suppression(self):
        from backend.app.db.repositories.memory_repository import MemoryRepository
        from backend.app.services.memory_privacy import forget_filter

        headers = {"X-API-Key": "default-memory-key"}
        self.client.post(
            "/memories",
            headers=headers,
            json={"key": "temp", "content": "偏好早晨看诊"},
        )
        with database.repository_connect() as connection:
            connection.execute(
                text(
                    "UPDATE agent_memories SET expires_at = '2020-01-01T00:00:00+00:00'"
                )
            )
        self.assertTrue(
            forget_filter("default", include_expired=True).matches("偏好早晨看诊")
        )
        self.assertEqual(MemoryRepository().purge_expired(household_id="default"), 1)
        self.assertEqual(
            self.client.get("/memories/manage", headers=headers).json(), []
        )
        self.assertTrue(forget_filter("default").matches("偏好早晨看诊"))


if __name__ == "__main__":
    unittest.main()
