import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.app.agent.checkpoint import SQLAlchemyCheckpointSaver
from backend.app.agent.handoff_graph import WorkflowHandoffGraph
from backend.app.db import database


class WorkflowHandoffGraphTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(database, "DATABASE_PATH", root / "test.db"))
        self.enterContext(patch.object(database, "DATA_DIRECTORY", root))
        database.initialize_database()

    def test_handoff_interrupt_resumes_and_is_idempotent(self) -> None:
        graph = WorkflowHandoffGraph(
            checkpointer=SQLAlchemyCheckpointSaver(household_id="default")
        )
        paused = asyncio.run(
            graph.start(
                request_id="a" * 32,
                workflow="calendar_appointment",
                selected_tools=["list_pets"],
            )
        )

        self.assertEqual(paused["status"], "paused")
        self.assertTrue(paused["interrupt_id"])
        self.assertEqual(
            SQLAlchemyCheckpointSaver(household_id="default").thread_status(
                "handoff:" + "a" * 32
            ),
            "paused",
        )
        resumed = asyncio.run(graph.resume(request_id="a" * 32, action="opened"))
        self.assertEqual(resumed["status"], "opened")
        self.assertEqual(
            SQLAlchemyCheckpointSaver(household_id="default").thread_status(
                "handoff:" + "a" * 32
            ),
            "completed",
        )
        self.assertEqual(resumed["selected_tools"], ["list_pets"])
        repeated = asyncio.run(graph.resume(request_id="a" * 32, action="opened"))
        self.assertEqual(repeated["status"], "opened")

        with self.assertRaises(LookupError):
            asyncio.run(
                WorkflowHandoffGraph(
                    checkpointer=SQLAlchemyCheckpointSaver(household_id="other")
                ).resume(request_id="a" * 32, action="opened")
            )

    def test_resolved_handoff_rejects_conflicting_decision(self) -> None:
        graph = WorkflowHandoffGraph(
            checkpointer=SQLAlchemyCheckpointSaver(household_id="default")
        )
        asyncio.run(
            graph.start(
                request_id="b" * 32,
                workflow="visit_summary_pdf",
                selected_tools=[],
            )
        )
        asyncio.run(graph.resume(request_id="b" * 32, action="cancelled"))
        with self.assertRaisesRegex(RuntimeError, "already been resolved"):
            asyncio.run(graph.resume(request_id="b" * 32, action="opened"))


if __name__ == "__main__":
    unittest.main()
