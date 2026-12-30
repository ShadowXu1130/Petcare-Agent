import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import func, select

from backend.app.agent.checkpoint import SQLAlchemyCheckpointSaver
from backend.app.db import database
from backend.app.db.models import AgentGraphCheckpoint, AgentGraphThread


class AgentCheckpointTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(database, "DATABASE_PATH", root / "test.db"))
        self.enterContext(patch.object(database, "DATA_DIRECTORY", root))
        database.initialize_database()

    def test_checkpoint_round_trip_is_household_scoped_and_deletable(self) -> None:
        saver = SQLAlchemyCheckpointSaver(household_id="default")
        config = {"configurable": {"thread_id": "thread-1", "checkpoint_ns": ""}}
        checkpoint = {
            "v": 4,
            "ts": "2026-12-17T12:00:00+00:00",
            "id": "1f000000-0000-7000-8000-000000000001",
            "channel_values": {"answer": "Mochi is registered."},
            "channel_versions": {"answer": 1},
            "versions_seen": {"__input__": {}},
        }

        saved = saver.put(config, checkpoint, {"source": "loop", "step": 1}, {})
        self.assertEqual(saver.thread_status("thread-1"), "active")
        saver.put_writes(saved, [("answer", "Mochi is registered.")], "task-1")
        restored = saver.get_tuple({"configurable": {"thread_id": "thread-1"}})

        self.assertIsNotNone(restored)
        self.assertEqual(restored.checkpoint, checkpoint)
        self.assertEqual(restored.metadata["step"], 1)
        self.assertEqual(
            restored.pending_writes,
            [("task-1", "answer", "Mochi is registered.")],
        )
        self.assertEqual(len(list(saver.list(config))), 1)
        self.assertIsNone(
            SQLAlchemyCheckpointSaver(household_id="other").get_tuple(config)
        )

        asyncio.run(saver.adelete_thread("thread-1"))
        self.assertIsNone(saver.get_tuple(config))
        self.assertIsNone(saver.thread_status("thread-1"))

    def test_retention_prunes_only_expired_completed_threads(self) -> None:
        saver = SQLAlchemyCheckpointSaver(household_id="default")
        checkpoint = {
            "v": 4,
            "ts": "2026-12-17T12:00:00+00:00",
            "id": "1f000000-0000-7000-8000-000000000002",
            "channel_values": {},
            "channel_versions": {},
            "versions_seen": {"__input__": {}},
        }
        for index, (thread_id, status) in enumerate(
            (
                ("old-completed", "completed"),
                ("recent-completed", "completed"),
                ("old-paused", "paused"),
            ),
            start=3,
        ):
            saver.put(
                {"configurable": {"thread_id": thread_id}},
                {**checkpoint, "id": checkpoint["id"][:-1] + str(index)},
                {"source": "loop", "step": 1},
                {},
            )
            saver.mark_thread(thread_id, status)

        old = datetime.now(timezone.utc) - timedelta(days=90)
        with database.repository_connect() as connection:
            connection.execute(
                AgentGraphThread.__table__.update()
                .where(
                    AgentGraphThread.household_id == "default",
                    AgentGraphThread.thread_id.in_(("old-completed", "old-paused")),
                )
                .values(completed_at=old, updated_at=old)
            )

        removed = saver.prune_completed(
            before=datetime.now(timezone.utc) - timedelta(days=30)
        )

        self.assertEqual(removed, ["old-completed"])
        self.assertIsNone(saver.thread_status("old-completed"))
        self.assertIsNone(
            saver.get_tuple({"configurable": {"thread_id": "old-completed"}})
        )
        self.assertEqual(saver.thread_status("recent-completed"), "completed")
        self.assertEqual(saver.thread_status("old-paused"), "paused")

    def test_compiled_agent_graph_persists_multiple_supersteps(self) -> None:
        from backend.app.agent.react_graph import (
            BoundedReActGraph,
            PetCareSupervisorGraph,
        )

        async def call_model(messages, tool_choice):
            del tool_choice
            if any(message.get("role") == "tool" for message in messages):
                return {"role": "assistant", "content": "done"}
            return {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "call-1",
                        "type": "function",
                        "function": {"name": "list_pets", "arguments": "{}"},
                    }
                ],
            }

        async def execute_tools(calls, count):
            return (
                [{"role": "tool", "tool_call_id": calls[0]["id"], "content": "[]"}],
                ["list_pets"],
                [("list_pets", [])],
                count + 1,
            )

        react = BoundedReActGraph(
            call_model=call_model,
            execute_tools=execute_tools,
            finalize=lambda message, tools, outputs: {
                "reply": message["content"],
                "selected_tools": tools,
                "tool_results": outputs,
            },
            initial_tool_choice="auto",
            max_tool_calls=3,
        )
        graph = PetCareSupervisorGraph(
            react_graph=react,
            specialist="records",
            checkpointer=SQLAlchemyCheckpointSaver(household_id="default"),
        )
        result = asyncio.run(
            graph.ainvoke(
                {
                    "messages": [{"role": "user", "content": "list pets"}],
                    "requested_tool_call_count": 0,
                    "selected_tools": [],
                    "tool_outputs": [],
                },
                thread_id="graph-thread",
            )
        )

        self.assertEqual(result["final_result"]["reply"], "done")
        with database.repository_connect() as connection:
            checkpoint_count = connection.execute(
                select(func.count())
                .select_from(AgentGraphCheckpoint)
                .where(
                    AgentGraphCheckpoint.household_id == "default",
                    AgentGraphCheckpoint.thread_id == "graph-thread",
                )
            ).scalar_one()
        self.assertGreaterEqual(checkpoint_count, 3)
        self.assertEqual(
            SQLAlchemyCheckpointSaver(household_id="default").thread_status(
                "graph-thread"
            ),
            "completed",
        )

    def test_retention_rechecks_lifecycle_after_selecting_candidates(self) -> None:
        saver = SQLAlchemyCheckpointSaver(household_id="default")
        config = {"configurable": {"thread_id": "reactivated"}}
        checkpoint = {
            "v": 4,
            "ts": "2026-12-17T12:00:00+00:00",
            "id": "1f000000-0000-7000-8000-000000000019",
            "channel_values": {},
            "channel_versions": {},
            "versions_seen": {},
        }
        saved = saver.put(config, checkpoint, {"source": "loop", "step": 1}, {})
        saver.put_writes(saved, [("example", "pending")], "task-1")
        saver.mark_thread("reactivated", "paused")
        with patch.object(saver, "list_completed", return_value=["reactivated"]):
            removed = saver.prune_completed(before=datetime.now(timezone.utc))
        self.assertEqual(removed, [])
        self.assertEqual(saver.thread_status("reactivated"), "paused")
        self.assertEqual(
            saver.get_tuple(config).pending_writes,
            [
                ("task-1", "example", "pending"),
            ],
        )

    def test_read_graph_exit_checkpoint_stores_evidence_once_and_restores_messages(
        self,
    ):
        import json

        from backend.app.agent.react_graph import (
            BoundedReActGraph,
            SpecialistExecutionGraph,
        )

        saver = SQLAlchemyCheckpointSaver(household_id="default")
        evidence = {"pets": [{"name": "Mochi", "description": "large record " * 200}]}
        content = json.dumps(evidence, ensure_ascii=False)
        observed_messages = []

        async def call_model(messages, tool_choice):
            if messages[-1].get("role") == "tool":
                observed_messages.append(messages[-1])
                return {"role": "assistant", "content": "done"}
            return {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "one",
                        "function": {"name": "list_pets", "arguments": "{}"},
                    }
                ],
            }

        async def execute_tools(calls, count):
            return (
                [{"role": "tool", "tool_call_id": "one", "content": content}],
                ["list_pets"],
                [("list_pets", evidence)],
                count + 1,
            )

        react = BoundedReActGraph(
            call_model=call_model,
            execute_tools=execute_tools,
            finalize=lambda message, tools, outputs: {"reply": message["content"]},
            initial_tool_choice="auto",
            max_tool_calls=3,
            compact_tool_messages=True,
        )
        graph = SpecialistExecutionGraph(
            react_graph=react,
            specialist="records",
            checkpointer=saver,
            durability="exit",
        )
        result = asyncio.run(
            graph.ainvoke(
                {"messages": [{"role": "user", "content": "list pets"}]},
                thread_id="compact-read",
            )
        )
        self.assertEqual(
            observed_messages,
            [
                {"role": "tool", "tool_call_id": "one", "content": content},
            ],
        )
        self.assertEqual(result["tool_outputs"], [("list_pets", evidence)])
        self.assertEqual(
            result["messages"][-1],
            {
                "role": "tool",
                "tool_call_id": "one",
                "_tool_result_index": 0,
            },
        )
        snapshots = list(saver.list({"configurable": {"thread_id": "compact-read"}}))
        self.assertEqual(len(snapshots), 1)
        stored = snapshots[0].checkpoint["channel_values"]
        self.assertEqual(stored["tool_outputs"], [["list_pets", evidence]])
        self.assertEqual(stored["messages"][-1], result["messages"][-1])

    def test_failed_read_only_graph_is_terminal_for_retention(self) -> None:
        from backend.app.agent.react_graph import (
            BoundedReActGraph,
            PetCareSupervisorGraph,
        )

        async def call_model(messages, tool_choice):
            del messages, tool_choice
            raise RuntimeError("synthetic model failure")

        async def execute_tools(calls, count):
            del calls
            return [], [], [], count

        react = BoundedReActGraph(
            call_model=call_model,
            execute_tools=execute_tools,
            finalize=lambda message, tools, outputs: {},
            initial_tool_choice="auto",
            max_tool_calls=3,
        )
        saver = SQLAlchemyCheckpointSaver(household_id="default")
        graph = PetCareSupervisorGraph(
            react_graph=react,
            specialist="records",
            checkpointer=saver,
        )

        with self.assertRaisesRegex(RuntimeError, "synthetic model failure"):
            asyncio.run(
                graph.ainvoke(
                    {
                        "messages": [{"role": "user", "content": "list pets"}],
                        "requested_tool_call_count": 0,
                        "selected_tools": [],
                        "tool_outputs": [],
                    },
                    thread_id="failed-read-thread",
                )
            )

        self.assertEqual(saver.thread_status("failed-read-thread"), "completed")


if __name__ == "__main__":
    unittest.main()
