import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from backend.app.agent.care_action_graph import CareActionApprovalGraph
from backend.app.agent.checkpoint import SQLAlchemyCheckpointSaver
from backend.app.agent.nodes.event_extractor import RuleBasedEventExtractor
from backend.app.db import database
from backend.app.schemas.care_event import CareEventCreate
from backend.app.services.care_event_service import CareEventService
from backend.app.services.chat_service import ChatService
from backend.app.services.pet_service import PetService


class CareActionApprovalGraphTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(database, "DATABASE_PATH", root / "test.db"))
        self.enterContext(patch.object(database, "DATA_DIRECTORY", root))
        database.initialize_database()
        self.pets = PetService()
        self.pets.create(household_id="default", name="DouDou", species="cat")
        self.events = CareEventService(pets=self.pets)
        self.service = ChatService(
            extractor=RuleBasedEventExtractor(),
            pets=self.pets,
            care_events=self.events,
        )

    def graph(self, household_id: str = "default") -> CareActionApprovalGraph:
        return CareActionApprovalGraph(
            household_id=household_id,
            checkpointer=SQLAlchemyCheckpointSaver(household_id=household_id),
            action_service=self.service,
            conversations=self.service.conversations,
        )

    @staticmethod
    def message() -> str:
        return "帮DouDou记录2026-12-10T18:30:00+08:00喂了一包猫粮"

    def test_prepare_pauses_before_write_and_approval_is_idempotent(self) -> None:
        graph = self.graph()
        prepared = graph.start(conversation_id="care-approval", message=self.message())

        self.assertEqual(prepared["status"], "awaiting_confirmation")
        self.assertEqual(
            self.events.list(household_id="default", pet_name=None, limit=20), []
        )
        snapshot = graph.graph.get_state(graph._config("care-approval"))
        self.assertTrue(snapshot.interrupts)

        approved = graph.resume(conversation_id="care-approval", action="approved")
        repeated = graph.resume(conversation_id="care-approval", action="approved")

        self.assertEqual(approved["status"], "completed")
        self.assertEqual(approved["care_event_id"], repeated["care_event_id"])
        self.assertEqual(
            len(self.events.list(household_id="default", pet_name=None, limit=20)),
            1,
        )
        with self.assertRaisesRegex(RuntimeError, "already been resolved"):
            graph.resume(conversation_id="care-approval", action="rejected")
        with self.assertRaises(LookupError):
            self.graph("other").resume(
                conversation_id="care-approval", action="approved"
            )

    def test_new_duplicate_requires_a_second_approval(self) -> None:
        graph = self.graph()
        prepared = graph.start(conversation_id="duplicate-race", message=self.message())
        self.assertEqual(prepared["status"], "awaiting_confirmation")
        self.events.create(
            CareEventCreate(
                pet_name="DouDou",
                event_type="feeding",
                occurred_at=datetime.fromisoformat("2026-12-10T18:30:00+08:00"),
                description="喂了一包猫粮",
                quantity="一包",
            ),
            household_id="default",
            idempotency_key="external-duplicate",
        )

        warning = graph.resume(conversation_id="duplicate-race", action="approved")
        self.assertEqual(warning["status"], "duplicate_warning")
        self.assertTrue(
            graph.graph.get_state(graph._config("duplicate-race")).interrupts
        )
        self.assertEqual(
            len(self.events.list(household_id="default", pet_name=None, limit=20)),
            1,
        )

        approved = graph.resume(conversation_id="duplicate-race", action="approved")
        self.assertEqual(approved["status"], "completed")
        self.assertEqual(
            len(self.events.list(household_id="default", pet_name=None, limit=20)),
            2,
        )

    def test_rejection_cancels_without_writing(self) -> None:
        graph = self.graph()
        graph.start(conversation_id="care-rejection", message=self.message())

        rejected = graph.resume(conversation_id="care-rejection", action="rejected")
        repeated = graph.resume(conversation_id="care-rejection", action="rejected")

        self.assertEqual(rejected["status"], "cancelled")
        self.assertEqual(repeated["status"], "cancelled")
        self.assertEqual(
            self.events.list(household_id="default", pet_name=None, limit=20), []
        )

    def test_expired_or_incompatible_approval_is_rejected(self) -> None:
        graph = self.graph()
        graph.start(conversation_id="expired-approval", message=self.message())
        config = graph._config("expired-approval")
        graph.graph.update_state(
            config,
            {
                "approval_expires_at": (
                    datetime.now(timezone.utc) - timedelta(seconds=1)
                ).isoformat()
            },
        )
        with self.assertRaisesRegex(RuntimeError, "expired"):
            graph.resume(conversation_id="expired-approval", action="approved")
        self.assertEqual(
            self.events.list(household_id="default", pet_name=None, limit=20), []
        )

        graph.start(conversation_id="old-version", message=self.message())
        graph.graph.update_state(
            graph._config("old-version"), {"workflow_version": "approval-v1"}
        )
        with self.assertRaisesRegex(RuntimeError, "incompatible"):
            graph.resume(conversation_id="old-version", action="approved")


if __name__ == "__main__":
    unittest.main()
