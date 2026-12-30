"""Regression coverage for repeatable, isolated demo data seeding."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.app.db import database
from scripts import seed_demo_data


class DemoSeedIdempotencyTests(unittest.TestCase):
    def test_running_seed_twice_does_not_duplicate_demo_data(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            data_directory = Path(temporary_directory) / "data"
            database_path = data_directory / "petcare.db"
            household_config = json.dumps(
                [
                    {
                        "id": "default",
                        "name": "Demo Test Household",
                        "api_key": "demo-test-key-1234567890",
                    }
                ]
            )
            with (
                patch.object(seed_demo_data, "DEMO_DATA_DIRECTORY", data_directory),
                patch.object(seed_demo_data, "DEMO_DATABASE_PATH", database_path),
                patch.object(database, "DATABASE_PATH", database_path),
                patch.dict(
                    os.environ,
                    {"PETCARE_HOUSEHOLDS_JSON": household_config},
                ),
                patch.object(sys, "argv", ["seed_demo_data.py"]),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                seed_demo_data.main()
                seed_demo_data.main()

                with database.connect() as connection:
                    counts = {
                        table: connection.execute(
                            f"SELECT COUNT(*) FROM {table}"
                        ).fetchone()[0]
                        for table in (
                            "care_events",
                            "knowledge_documents",
                            "knowledge_chunks",
                            "reminders",
                        )
                    }
                    idempotency_keys = {
                        row[0]
                        for row in connection.execute(
                            "SELECT idempotency_key FROM care_events"
                        )
                    }

        self.assertEqual(
            counts,
            {
                "care_events": 3,
                "knowledge_documents": 1,
                "knowledge_chunks": 1,
                "reminders": 1,
            },
        )
        self.assertEqual(
            idempotency_keys,
            {
                "default:demo:mochi-feeding",
                "default:demo:mochi-visit",
                "default:demo:milo-weight",
            },
        )


if __name__ == "__main__":
    unittest.main()
