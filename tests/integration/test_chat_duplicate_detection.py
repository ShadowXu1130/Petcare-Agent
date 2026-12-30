"""Integration checks for chat duplicate warnings and cancellation."""

import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from backend.app.agent.nodes.event_extractor import RuleBasedEventExtractor
from backend.app.db import database
from backend.app.db.repositories.household_repository import HouseholdRepository
from backend.app.schemas.care_event import CareEventCreate
from backend.app.services.care_event_service import CareEventService
from backend.app.services.chat_service import ChatService
from backend.app.services.pet_service import PetService


class ChatDuplicateDetectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_directory = tempfile.TemporaryDirectory()
        root = Path(self.temp_directory.name)
        self.database_path_patch = patch.object(
            database, "DATABASE_PATH", root / "test.db"
        )
        self.data_directory_patch = patch.object(database, "DATA_DIRECTORY", root)
        self.database_path_patch.start()
        self.data_directory_patch.start()
        self.environment_patch = patch.dict(
            os.environ,
            {
                "PETCARE_API_KEY": "test-household-key",
                "PETCARE_HOUSEHOLDS_JSON": json.dumps(
                    [
                        {
                            "id": "default",
                            "name": "Test Household",
                            "api_key": "test-household-key",
                        }
                    ]
                ),
            },
        )
        self.environment_patch.start()
        database.initialize_database()
        self.household_id = HouseholdRepository().resolve_api_key("test-household-key")
        self.pets = PetService()
        self.pets.create(
            household_id=self.household_id,
            name="DouDou",
            species="cat",
        )
        self.care_events = CareEventService(pets=self.pets)
        self.chat = ChatService(
            extractor=RuleBasedEventExtractor(),
            pets=self.pets,
            care_events=self.care_events,
        )

    def tearDown(self) -> None:
        self.environment_patch.stop()
        self.data_directory_patch.stop()
        self.database_path_patch.stop()
        self.temp_directory.cleanup()

    def test_registered_name_alone_fills_pending_draft_without_model(self) -> None:
        self.pets.create(household_id=self.household_id, name="Mochi", species="cat")
        conversation_id = "name-only-clarification"
        self.chat.conversations.save(
            conversation_id=conversation_id,
            household_id=self.household_id,
            status="collecting",
            original_message="记录喂了一包猫粮",
            draft={
                "pet_name": None,
                "event_type": "feeding",
                "occurred_at": "2026-12-15T20:00:00+08:00",
                "description": "喂了一包猫粮",
            },
        )
        with patch.object(self.chat.extractor, "extract") as extract:
            result = self.chat.handle(
                "mo chi", conversation_id, household_id=self.household_id
            )
        extract.assert_not_called()
        self.assertEqual(result["status"], "awaiting_confirmation")
        self.assertEqual(result["draft"]["pet_name"], "Mochi")
        self.assertEqual(result["draft"]["description"], "喂了一包猫粮")
        blocked = self.chat.handle(
            "yes",
            conversation_id,
            household_id=self.household_id,
            allow_resolution=False,
        )
        self.assertEqual(blocked["status"], "awaiting_confirmation")
        self.assertEqual(
            self.care_events.list(
                household_id=self.household_id, pet_name="Mochi", limit=20
            ),
            [],
        )

    def test_clarification_is_single_slot_and_stops_after_bounded_rounds(self) -> None:
        conversation_id = "bounded-clarification"
        first = self.chat.handle(
            "记录一下", conversation_id, household_id=self.household_id
        )
        self.assertEqual(first["status"], "collecting")
        self.assertIn("宠物名字", first["reply"])
        self.assertNotIn("护理事件类型、", first["reply"])
        result = first
        for _ in range(self.chat.MAX_CLARIFICATION_ROUNDS):
            result = self.chat.handle(
                "不知道", conversation_id, household_id=self.household_id
            )
            if result["status"] == "cancelled":
                break
        self.assertEqual(result["status"], "cancelled")
        self.assertIn("没有写入数据库", result["reply"])

    def test_duplicate_is_warned_before_confirmation_and_cancel_does_not_save(self):
        self._create_existing_feeding_event()

        duplicate = self.chat.handle(
            "帮DouDou记录2026-12-10T18:30:00+08:00喂了一包猫粮",
            "duplicate-chat",
            household_id=self.household_id,
        )

        self.assertEqual(duplicate["status"], "duplicate_warning")
        self.assertIn("发现一条可能重复的记录", duplicate["reply"])
        self.assertEqual(
            len(
                self.care_events.list(
                    household_id=self.household_id,
                    pet_name="DouDou",
                    limit=20,
                )
            ),
            1,
        )

        cancelled = self.chat.handle(
            "取消",
            "duplicate-chat",
            household_id=self.household_id,
        )

        self.assertEqual(cancelled["status"], "cancelled")
        self.assertIn("我没有保存这条记录", cancelled["reply"])
        self.assertEqual(
            len(
                self.care_events.list(
                    household_id=self.household_id,
                    pet_name="DouDou",
                    limit=20,
                )
            ),
            1,
        )

    def test_duplicate_can_be_saved_after_explicit_override(self):
        self._create_existing_feeding_event()

        warning = self.chat.handle(
            "帮DouDou记录2026-12-10T18:30:00+08:00喂了一包猫粮",
            "duplicate-override-chat",
            household_id=self.household_id,
        )
        saved = self.chat.handle(
            "仍然保存",
            "duplicate-override-chat",
            household_id=self.household_id,
        )

        self.assertEqual(warning["status"], "duplicate_warning")
        self.assertEqual(saved["status"], "completed")
        self.assertIsNotNone(saved["care_event_id"])
        self.assertEqual(
            len(
                self.care_events.list(
                    household_id=self.household_id,
                    pet_name="DouDou",
                    limit=20,
                )
            ),
            2,
        )

    def _create_existing_feeding_event(self) -> None:
        self.care_events.create(
            CareEventCreate(
                pet_name="DouDou",
                event_type="feeding",
                occurred_at=datetime.fromisoformat("2026-12-10T18:30:00+08:00"),
                description="喂了一包猫粮",
                quantity="一包",
            ),
            household_id=self.household_id,
            idempotency_key=None,
        )
