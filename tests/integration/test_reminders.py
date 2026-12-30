"""Integration checks for household-scoped one-time pet reminders."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.api.v1.routes.reminders import router as reminders_router
from backend.app.db import database
from backend.app.services.pet_service import PetService


class ReminderWorkflowTests(unittest.TestCase):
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
                "PETCARE_API_KEY": "test-default-household-key",
                "PETCARE_HOUSEHOLDS_JSON": json.dumps(
                    [
                        {
                            "id": "default",
                            "name": "Test Household",
                            "api_key": "test-default-household-key",
                        },
                        {
                            "id": "other",
                            "name": "Other Test Household",
                            "api_key": "test-other-household-key",
                        },
                    ]
                ),
            },
        )
        self.environment_patch.start()
        database.initialize_database()

        pets = PetService()
        pets.create(household_id="default", name="DouDou", species="cat")
        pets.create(household_id="other", name="DouDou", species="cat")

        app = FastAPI()
        app.include_router(reminders_router, prefix="/api/v1/reminders")
        self.client = TestClient(app)
        self.default_headers = {"X-API-Key": "test-default-household-key"}
        self.other_headers = {"X-API-Key": "test-other-household-key"}

    def tearDown(self) -> None:
        self.environment_patch.stop()
        self.data_directory_patch.stop()
        self.database_path_patch.stop()
        self.temp_directory.cleanup()

    def test_create_list_cancel_and_household_isolation(self) -> None:
        response = self.client.post(
            "/api/v1/reminders",
            headers=self.default_headers,
            json={
                "pet_name": "DouDou",
                "title": "吃饭",
                "due_at": "2099-01-01T09:00:00+08:00",
            },
        )

        self.assertEqual(response.status_code, 201)
        reminder = response.json()
        self.assertEqual(reminder["status"], "scheduled")
        self.assertEqual(reminder["due_state"], "upcoming")
        self.assertEqual(reminder["due_at"], "2099-01-01T01:00:00Z")

        default_list = self.client.get(
            "/api/v1/reminders", headers=self.default_headers
        )
        other_list = self.client.get("/api/v1/reminders", headers=self.other_headers)
        self.assertEqual(default_list.status_code, 200)
        self.assertEqual([item["id"] for item in default_list.json()], [reminder["id"]])
        self.assertEqual(other_list.status_code, 200)
        self.assertEqual(other_list.json(), [])

        cross_household_cancel = self.client.post(
            f"/api/v1/reminders/{reminder['id']}/cancel",
            headers=self.other_headers,
        )
        self.assertEqual(cross_household_cancel.status_code, 404)

        cancelled = self.client.post(
            f"/api/v1/reminders/{reminder['id']}/cancel",
            headers=self.default_headers,
        )
        self.assertEqual(cancelled.status_code, 200)
        self.assertEqual(cancelled.json()["status"], "cancelled")
        self.assertEqual(cancelled.json()["due_state"], "cancelled")

        pending = self.client.get("/api/v1/reminders", headers=self.default_headers)
        including_cancelled = self.client.get(
            "/api/v1/reminders?include_cancelled=true",
            headers=self.default_headers,
        )
        self.assertEqual(pending.json(), [])
        self.assertEqual(len(including_cancelled.json()), 1)

    def test_due_state_timezone_and_registered_pet_validation(self) -> None:
        due = self.client.post(
            "/api/v1/reminders",
            headers=self.default_headers,
            json={
                "pet_name": "DouDou",
                "title": "过期提醒",
                "due_at": "2020-01-01T09:00:00+08:00",
            },
        )
        self.assertEqual(due.status_code, 201)
        self.assertEqual(due.json()["due_state"], "due")

        missing_timezone = self.client.post(
            "/api/v1/reminders",
            headers=self.default_headers,
            json={
                "pet_name": "DouDou",
                "title": "缺少时区",
                "due_at": "2099-01-01T09:00:00",
            },
        )
        self.assertEqual(missing_timezone.status_code, 422)

        unknown_pet = self.client.post(
            "/api/v1/reminders",
            headers=self.default_headers,
            json={
                "pet_name": "UnknownPet",
                "title": "未注册宠物",
                "due_at": "2099-01-01T09:00:00+08:00",
            },
        )
        self.assertEqual(unknown_pet.status_code, 404)


if __name__ == "__main__":
    unittest.main()
