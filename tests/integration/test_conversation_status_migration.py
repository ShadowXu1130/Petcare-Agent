"""Regression coverage for upgrading legacy conversation status constraints."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.app.db import database
from backend.app.db.repositories.conversation_repository import ConversationRepository


class ConversationStatusMigrationTests(unittest.TestCase):
    def test_legacy_table_preserves_rows_and_accepts_duplicate_warning(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            database_path = Path(temporary_directory) / "petcare.db"
            household_config = json.dumps(
                [
                    {
                        "id": "default",
                        "name": "Test Household",
                        "api_key": "test-key-1234567890",
                    }
                ]
            )
            with (
                patch.object(database, "DATABASE_PATH", database_path),
                patch.dict(os.environ, {"PETCARE_HOUSEHOLDS_JSON": household_config}),
            ):
                database.initialize_database()

                draft = {
                    "pet_name": "Mochi",
                    "event_type": "feeding",
                    "occurred_at": "2026-12-10T18:30:00+08:00",
                    "description": "喂了一包猫粮",
                    "quantity": "一包",
                }
                with database.connect() as connection:
                    connection.execute("DROP TABLE agent_conversations")
                    connection.execute(
                        """
                        CREATE TABLE agent_conversations (
                            conversation_id TEXT PRIMARY KEY,
                            household_id TEXT NOT NULL REFERENCES households(id),
                            status TEXT NOT NULL CHECK (
                                status IN (
                                    'collecting', 'awaiting_confirmation',
                                    'completed', 'cancelled'
                                )
                            ),
                            draft_json TEXT NOT NULL,
                            original_message TEXT NOT NULL,
                            care_event_id TEXT,
                            updated_at TEXT NOT NULL
                        )
                        """
                    )
                    connection.execute(
                        """
                        INSERT INTO agent_conversations (
                            conversation_id, household_id, status, draft_json,
                            original_message, care_event_id, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            "legacy-conversation",
                            "default",
                            "awaiting_confirmation",
                            json.dumps(draft, ensure_ascii=False),
                            "帮Mochi记录今天喂了一包猫粮",
                            None,
                            "2026-12-10T10:00:00+00:00",
                        ),
                    )

                # Application startup performs the schema upgrade.
                database.initialize_database()

                repository = ConversationRepository()
                migrated = repository.get(
                    "legacy-conversation",
                    household_id="default",
                )
                self.assertIsNotNone(migrated)
                self.assertEqual(migrated["status"], "awaiting_confirmation")
                self.assertEqual(migrated["draft"], draft)
                self.assertEqual(
                    migrated["original_message"],
                    "帮Mochi记录今天喂了一包猫粮",
                )
                self.assertEqual(migrated["updated_at"], "2026-12-10T10:00:00+00:00")

                repository.save(
                    conversation_id="legacy-conversation",
                    household_id="default",
                    status="duplicate_warning",
                    draft=draft,
                    original_message="帮Mochi记录今天喂了一包猫粮",
                )
                updated = repository.get(
                    "legacy-conversation",
                    household_id="default",
                )
                self.assertIsNotNone(updated)
                self.assertEqual(updated["status"], "duplicate_warning")
                self.assertEqual(updated["draft"], draft)
