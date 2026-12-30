"""API checks for the durable care-action approval graph."""

import json
import multiprocessing
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError
from uuid import UUID
import base64
from io import BytesIO
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from sqlalchemy import update

from backend.app.agent.nodes.event_extractor import RuleBasedEventExtractor
from backend.app.api.v1.routes import agent as agent_routes
from backend.app.api.v1.routes import chat as chat_routes
from backend.app.api.v1.routes import care_events as care_routes
from backend.app.agent.checkpoint import SQLAlchemyCheckpointSaver
from backend.app.db import database
from backend.app.db.models import HouseholdAPIKey
from backend.app.services.care_event_service import CareEventService
from backend.app.services.chat_service import ChatService
from backend.app.services.pet_service import PetService
from backend.app.workers.external_action_worker import recover_due_external_actions


def crash_visit_plan_after_calendar(
    db_path, household_config, key_id, operation_id, writes_path
):
    os.environ.update(
        PETCARE_DATABASE_BACKEND="sqlite",
        PETCARE_DATABASE_PATH=db_path,
        PETCARE_DATA_DIRECTORY=str(Path(db_path).parent),
        PETCARE_HOUSEHOLDS_JSON=household_config,
    )
    provider = Mock(calendar_id="calendar@example.com", name="Calendar")

    def create_event(*args):
        with Path(writes_path).open("a", encoding="utf-8") as journal:
            journal.write("calendar_created\n")
            journal.flush()
            os.fsync(journal.fileno())
        return {"external_calendar_url": "https://calendar.google.com/fixture"}

    def stop_after_calendar(operation, state, household_id):
        calendar, _ = agent_routes.visit_plan_children(state, household_id)
        agent_routes.resume_external_action(
            calendar["conversation_id"], calendar, household_id, action="approved"
        )
        os._exit(73)

    provider.create_event.side_effect = create_event
    with (
        patch.object(database, "DATABASE_PATH", Path(db_path)),
        patch.object(database, "DATA_DIRECTORY", Path(db_path).parent),
        patch.object(agent_routes, "configured_calendar", return_value=provider),
        patch.object(
            agent_routes, "execute_visit_plan", side_effect=stop_after_calendar
        ),
    ):
        agent_routes.run_visit_plan(
            UUID(operation_id), "default", approving_key_id=key_id
        )


class AgentActionGraphAPITests(unittest.TestCase):
    SUMMARY_CONTEXT = {
        "summary_pet_name": "DouDou",
        "summary_start": "2026-12-01T00:00:00+08:00",
        "summary_end": "2026-12-02T00:00:00+08:00",
        "summary_event_ids": [],
    }

    def valid_pdf_base64(self) -> str:
        digest = self.summary_context()["summary_manifest_sha256"]
        output = BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=595, height=842)
        writer.add_metadata({"/Producer": "PetCare", "/PetCareManifest": digest})
        writer.write(output)
        return base64.b64encode(output.getvalue()).decode()

    def summary_context(self) -> dict:
        response = self.client.get(
            "/api/v1/care-events/visit-summary",
            headers=self.headers,
            params={
                key.removeprefix("summary_"): value
                for key, value in self.SUMMARY_CONTEXT.items()
                if key != "summary_event_ids"
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        return {
            **self.SUMMARY_CONTEXT,
            "summary_manifest_sha256": response.json()["manifest_sha256"],
        }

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
                "PETCARE_GOOGLE_CALENDAR_HOUSEHOLD_ID": "",
                "PETCARE_SMTP_HOUSEHOLD_ID": "",
                "PETCARE_HOUSEHOLDS_JSON": json.dumps(
                    [
                        {
                            "id": "default",
                            "name": "Test Household",
                            "api_key": "test-default-household-key",
                        },
                        {
                            "id": "other",
                            "name": "Other Household",
                            "api_key": "test-other-household-key",
                        },
                    ]
                ),
            },
        )
        self.environment_patch.start()
        database.initialize_database()
        self.pets = PetService()
        self.pets.create(household_id="default", name="DouDou", species="cat")
        self.events = CareEventService(pets=self.pets)
        self.service = ChatService(
            extractor=RuleBasedEventExtractor(),
            pets=self.pets,
            care_events=self.events,
        )
        self.action_service_patch = patch.object(
            agent_routes, "action_service", self.service
        )
        self.chat_service_patch = patch.object(chat_routes, "service", self.service)
        self.action_service_patch.start()
        self.chat_service_patch.start()
        app = FastAPI()
        app.include_router(agent_routes.router, prefix="/api/v1/agent")
        app.include_router(chat_routes.router, prefix="/api/v1/chat")
        app.include_router(care_routes.router, prefix="/api/v1/care-events")
        self.client = TestClient(app)
        self.headers = {"X-API-Key": "test-default-household-key"}

    def tearDown(self) -> None:
        self.client.close()
        self.chat_service_patch.stop()
        self.action_service_patch.stop()
        self.environment_patch.stop()
        self.data_directory_patch.stop()
        self.database_path_patch.stop()
        self.temp_directory.cleanup()

    @staticmethod
    def message() -> str:
        return "帮DouDou记录2026-12-10T18:30:00+08:00喂了一包猫粮"

    def care_events(self) -> list[dict]:
        return self.events.list(household_id="default", pet_name=None, limit=20)

    def test_parallel_care_creation_keeps_the_original_payload_after_edit(self):
        url = "/api/v1/care-events"
        headers = {**self.headers, "Idempotency-Key": "immutable-care-request"}
        payload = {
            "pet_name": "DouDou",
            "event_type": "feeding",
            "description": "湿粮",
            "occurred_at": "2026-12-01T09:00:00+08:00",
            "quantity": "1袋",
        }
        with ThreadPoolExecutor(max_workers=2) as pool:
            workers = [
                pool.submit(self.client.post, url, headers=headers, json=payload)
                for _ in range(2)
            ]
            first, replay = [work.result() for work in workers]
        self.assertEqual(sorted((first.status_code, replay.status_code)), [200, 201])
        self.assertEqual(first.json(), replay.json())
        event_id = first.json()["id"]
        edited = {**payload, "quantity": "2袋"}
        self.assertEqual(
            self.client.patch(
                f"{url}/{event_id}", headers=headers, json=edited
            ).status_code,
            200,
        )
        equivalent = {**payload, "occurred_at": "2026-12-01T01:00:00Z"}
        retry = self.client.post(url, headers=headers, json=equivalent)
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(retry.json(), first.json())
        self.assertEqual(
            self.client.post(url, headers=headers, json=edited).status_code, 409
        )
        self.assertEqual(len(self.care_events()), 1)
        self.assertEqual(self.care_events()[0]["quantity"], "2袋")

    def test_care_confirmation_rolls_back_event_when_completion_cannot_be_saved(self):
        prepared = self.client.post(
            "/api/v1/agent/actions",
            headers=self.headers,
            json={"message": self.message()},
        ).json()
        path = f"/api/v1/agent/actions/{prepared['conversation_id']}/approve"
        original = self.service.conversations.save

        def fail_completed(**values):
            if values["status"] == "completed":
                raise RuntimeError("simulated local failure")
            return original(**values)

        with patch.object(
            self.service.conversations, "save", side_effect=fail_completed
        ):
            first = self.client.post(
                path, headers=self.headers, json={"confirmed": True}
            )
        self.assertEqual(first.status_code, 409)
        self.assertEqual(self.care_events(), [])
        replay = self.client.post(path, headers=self.headers, json={"confirmed": True})
        self.assertEqual(replay.json()["status"], "completed")
        self.assertEqual(len(self.care_events()), 1)

    def test_existing_care_record_recovers_an_incomplete_legacy_confirmation(self):
        prepared = self.client.post(
            "/api/v1/agent/actions",
            headers=self.headers,
            json={"message": self.message()},
        ).json()
        from backend.app.schemas.care_event import CareEventCreate

        record, _ = self.events.create(
            CareEventCreate.model_validate(prepared["draft"]),
            household_id="default",
            idempotency_key=f"chat:{prepared['conversation_id']}",
        )
        replay = self.client.post(
            f"/api/v1/agent/actions/{prepared['conversation_id']}/approve",
            headers=self.headers,
            json={"confirmed": True},
        )
        self.assertEqual(replay.json()["status"], "completed")
        self.assertEqual(replay.json()["care_event_id"], record["id"])
        self.assertEqual(len(self.care_events()), 1)

    def test_visit_plan_compensates_on_definite_email_rejection(self):
        self._assert_visit_plan_after_email_failure(
            agent_routes.EmailNotSubmitted("rejected"),
            "COMPENSATED",
            "FAILED",
            "PARTIAL_SUCCESS",
        )

    def test_visit_plan_preserves_calendar_when_mail_acceptance_is_unknown(self):
        self._assert_visit_plan_after_email_failure(
            TimeoutError("reply lost"),
            "SUCCESS",
            "UNKNOWN",
            "NEEDS_REVIEW",
        )

    def test_worker_resumes_an_approved_visit_plan_after_calendar_completion(self):
        self._assert_visit_plan_after_email_failure(
            None, "SUCCESS", "SUCCESS", "SUCCESS", interrupt_after_calendar=True
        )

    def test_process_exit_after_calendar_allows_worker_to_continue_email(self):
        self._assert_visit_plan_after_email_failure(
            None,
            "SUCCESS",
            "SUCCESS",
            "SUCCESS",
            interrupt_after_calendar=True,
            real_process_exit=True,
        )

    def test_revoked_approver_blocks_recovery_after_calendar_creation(self):
        self._assert_visit_plan_after_email_failure(
            None,
            "SUCCESS",
            "PENDING",
            "AWAITING_APPROVAL",
            interrupt_after_calendar=True,
            revoke_before_recovery=True,
            real_process_exit=True,
        )

    def test_changed_summary_blocks_visit_plan_before_any_external_action(self):
        self._assert_visit_plan_after_email_failure(
            None, "SKIPPED", "FAILED", "PARTIAL_SUCCESS", change_summary=True
        )

    def test_expired_visit_plan_approval_requires_confirmation_before_writing(self):
        self._assert_visit_plan_after_email_failure(
            None, "SUCCESS", "SUCCESS", "SUCCESS", expire_approval=True
        )

    def test_two_recovery_workers_write_visit_plan_once(self):
        self._assert_visit_plan_after_email_failure(
            None, "SUCCESS", "SUCCESS", "SUCCESS", race_workers=True
        )

    def _assert_visit_plan_after_email_failure(
        self,
        error,
        calendar_status,
        mail_status,
        overall,
        *,
        interrupt_after_calendar=False,
        revoke_before_recovery=False,
        real_process_exit=False,
        change_summary=False,
        permission_probe=None,
        expire_approval=False,
        race_workers=False,
    ):
        from unittest.mock import Mock

        if change_summary or interrupt_after_calendar:
            recorded = self.client.post(
                "/api/v1/care-events",
                headers=self.headers,
                json={
                    "pet_name": "DouDou",
                    "event_type": "feeding",
                    "occurred_at": "2026-12-01T18:00:00+08:00",
                    "description": "喂食",
                    "quantity": "半包",
                },
            )
            self.assertEqual(recorded.status_code, 201)
            event_id = recorded.json()["id"]
            self.SUMMARY_CONTEXT = {
                **self.SUMMARY_CONTEXT,
                "summary_event_ids": [event_id],
            }

        provider = Mock(calendar_id="calendar@example.com")
        provider.name = "Calendar"
        provider.create_event.return_value = {
            "external_calendar_url": "https://calendar.google.com/fixture"
        }
        sender = Mock()
        sender.send.side_effect = error or (
            lambda draft, operation_id: agent_routes.summary_message_id(operation_id)
        )
        with (
            patch.object(agent_routes, "configured_calendar", return_value=provider),
            patch.object(
                agent_routes.SummaryEmailSender, "for_household", return_value=sender
            ),
        ):
            calendar = self.client.post(
                "/api/v1/agent/actions/calendar",
                headers=self.headers,
                json={
                    "message": "安排复诊",
                    "pet_name": "DouDou",
                    "starts_at": "2030-12-20T10:00:00+08:00",
                },
            ).json()
            email = self.client.post(
                "/api/v1/agent/actions/summary-email",
                headers=self.headers,
                json={
                    "recipient": "vet@example.com",
                    "subject": "Visit",
                    "body": "Attached.",
                    "pdf_base64": self.valid_pdf_base64(),
                    **self.summary_context(),
                },
            ).json()
            plan = self.client.post(
                "/api/v1/agent/actions/visit-plans",
                headers=self.headers,
                json={
                    "calendar_operation_id": calendar["conversation_id"],
                    "email_operation_id": email["conversation_id"],
                    "compensate_on_email_rejection": True,
                },
            )
            self.assertEqual(plan.status_code, 200, plan.text)
            self.assertEqual(
                plan.json()["steps"],
                {"report": "SUCCESS", "calendar": "PENDING", "email": "PENDING"},
            )
            upload = f"/api/v1/agent/actions/{email['conversation_id']}/approve"
            self.assertEqual(
                self.client.post(
                    upload, headers=self.headers, json={"confirmed": True}
                ).status_code,
                409,
            )
            endpoint = f"/api/v1/agent/actions/visit-plans/{plan.json()['operation_id']}/advance"
            plan_url = endpoint.removesuffix("/advance")
            attachment = (
                f"/api/v1/agent/actions/summary-email/{email['conversation_id']}"
                "/attachment.pdf"
            )
            if permission_probe:
                caller, surface = permission_probe
                method, path = {
                    "status": ("GET", plan_url),
                    "timeline": ("GET", plan_url + "/events"),
                    "advance": ("POST", endpoint),
                    "child_approval": ("POST", upload),
                    "attachment": ("GET", attachment),
                }[surface]
                key_update = update(HouseholdAPIKey).where(
                    HouseholdAPIKey.household_id == "default"
                )
                if caller == "revoked":
                    with database.repository_connect() as connection:
                        connection.execute(
                            key_update.values(revoked_at=datetime.now(timezone.utc))
                        )
                try:
                    blocked = self.client.request(
                        method,
                        path,
                        headers=self.headers
                        if caller == "revoked"
                        else {"X-API-Key": "test-other-household-key"},
                        **({"json": {"confirmed": True}} if method == "POST" else {}),
                    )
                    self.assertEqual(
                        blocked.status_code,
                        401 if caller == "revoked" else 404,
                        blocked.text,
                    )
                    provider.create_event.assert_not_called()
                    provider.cancel_event.assert_not_called()
                    sender.send.assert_not_called()
                finally:
                    if caller == "revoked":
                        with database.repository_connect() as connection:
                            connection.execute(key_update.values(revoked_at=None))
                untouched = self.client.get(plan_url, headers=self.headers)
                self.assertEqual(untouched.status_code, 200, untouched.text)
                self.assertEqual(untouched.json()["steps"], plan.json()["steps"])
            if expire_approval or race_workers:
                operation_id = plan.json()["operation_id"]
                current = agent_routes.conversations.get(
                    operation_id, household_id="default"
                )
                key_id = agent_routes.households.active_key_id(
                    household_id="default", api_key=self.headers["X-API-Key"]
                )
                now = datetime.now(timezone.utc)
                deadline = now + timedelta(seconds=-5 if expire_approval else 300)
                agent_routes.conversations.transition_pending(
                    operation_id,
                    household_id="default",
                    status="collecting",
                    expected_status="collecting",
                    expected_draft=current["draft"],
                    draft={
                        **current["draft"],
                        "_advance_authorized_until": deadline.isoformat(),
                        "_advance_approving_key_id": key_id,
                    },
                    external_work_at=now - timedelta(seconds=1),
                )
            if expire_approval:
                recover_due_external_actions()
                recovered = self.client.get(plan_url, headers=self.headers).json()
                self.assertEqual(recovered["steps"], plan.json()["steps"])
                timeline = self.client.get(
                    plan_url + "/events", headers=self.headers
                ).json()
                self.assertEqual(timeline["events"][-1]["phase"], "AWAITING_APPROVAL")
                provider.create_event.assert_not_called()
                provider.cancel_event.assert_not_called()
                sender.send.assert_not_called()
            if change_summary:
                updated = self.client.patch(
                    f"/api/v1/care-events/{event_id}",
                    headers=self.headers,
                    json={
                        "pet_name": "DouDou",
                        "event_type": "feeding",
                        "occurred_at": "2026-12-01T18:00:00+08:00",
                        "description": "喂食",
                        "quantity": "一包",
                    },
                )
                self.assertEqual(updated.status_code, 200)
                for _ in range(2):
                    result = self.client.post(
                        endpoint, headers=self.headers, json={"confirmed": True}
                    )
                    self.assertEqual(result.status_code, 200, result.text)
                    self.assertEqual(result.json()["status"], overall)
                    self.assertEqual(result.json()["next_action"], "REGENERATE_SUMMARY")
                    self.assertEqual(
                        result.json()["steps"],
                        {
                            "report": "STALE",
                            "calendar": calendar_status,
                            "email": mail_status,
                        },
                    )
                provider.create_event.assert_not_called()
                provider.cancel_event.assert_not_called()
                sender.send.assert_not_called()
                return
            if interrupt_after_calendar:
                operation_id = plan.json()["operation_id"]
                unapproved = agent_routes.conversations.get(
                    operation_id, household_id="default"
                )
                agent_routes.conversations.transition_pending(
                    operation_id,
                    household_id="default",
                    status="collecting",
                    expected_status="collecting",
                    expected_draft=unapproved["draft"],
                    draft=unapproved["draft"],
                    external_work_at=datetime.now(timezone.utc) - timedelta(seconds=1),
                )
                recover_due_external_actions()
                provider.create_event.assert_not_called()
                sender.send.assert_not_called()
                original_execute = agent_routes.execute_visit_plan
                transition = agent_routes.conversations.transition_pending

                def interrupt(operation, state, household_id):
                    calendar_state, _ = agent_routes.visit_plan_children(
                        state, household_id
                    )
                    agent_routes.resume_external_action(
                        calendar_state["conversation_id"],
                        calendar_state,
                        household_id,
                        action="approved",
                    )
                    raise RuntimeError("fixture interrupted between plan steps")

                def leave_lease_for_worker(target, **kwargs):
                    if (
                        target == operation_id
                        and "_advance_expires_at" in kwargs.get("expected_draft", {})
                        and "_advance_expires_at" not in kwargs["draft"]
                    ):
                        return False
                    return transition(target, **kwargs)

                if real_process_exit:
                    writes = Path(self.temp_directory.name) / "calendar-writes.log"
                    key_id = agent_routes.households.active_key_id(
                        household_id="default", api_key=self.headers["X-API-Key"]
                    )
                    self.assertIsNotNone(key_id)
                    process = multiprocessing.get_context("spawn").Process(
                        target=crash_visit_plan_after_calendar,
                        args=(
                            str(database.DATABASE_PATH),
                            os.environ["PETCARE_HOUSEHOLDS_JSON"],
                            key_id,
                            operation_id,
                            str(writes),
                        ),
                    )
                    process.start()
                    process.join(timeout=15)
                    if process.is_alive():
                        process.terminate()
                        process.join(timeout=5)
                        self.fail(
                            "Visit-plan child did not finish within the test deadline"
                        )
                    self.assertEqual(process.exitcode, 73)
                    self.assertEqual(
                        writes.read_text().splitlines(), ["calendar_created"]
                    )
                else:
                    with (
                        patch.object(
                            agent_routes, "execute_visit_plan", side_effect=interrupt
                        ),
                        patch.object(
                            agent_routes.conversations,
                            "transition_pending",
                            side_effect=leave_lease_for_worker,
                        ),
                    ):
                        with self.assertRaisesRegex(
                            RuntimeError, "interrupted between"
                        ):
                            self.client.post(
                                endpoint, headers=self.headers, json={"confirmed": True}
                            )
                sender.send.assert_not_called()
                saved = agent_routes.conversations.get(
                    operation_id, household_id="default"
                )
                self.assertIsNotNone(saved["external_work_at"])
                self.assertIn("_advance_expires_at", saved["draft"])
                expired_at = datetime.now(timezone.utc) - timedelta(seconds=1)
                with patch.object(
                    agent_routes, "execute_visit_plan", wraps=original_execute
                ):
                    agent_routes.conversations.transition_pending(
                        operation_id,
                        household_id="default",
                        status="collecting",
                        expected_status="collecting",
                        expected_draft=saved["draft"],
                        draft={
                            **saved["draft"],
                            "_advance_expires_at": expired_at.isoformat(),
                        },
                        external_work_at=expired_at,
                    )
                    if revoke_before_recovery:
                        with database.repository_connect() as connection:
                            connection.execute(
                                update(HouseholdAPIKey)
                                .where(HouseholdAPIKey.household_id == "default")
                                .values(revoked_at=datetime.now(timezone.utc))
                            )
                        recover_due_external_actions()
                        recover_due_external_actions()
                        current = agent_routes.conversations.get(
                            operation_id, household_id="default"
                        )
                        self.assertIsNone(current["external_work_at"])
                        self.assertEqual(
                            current["draft"]["_visit_plan_events"][-1]["phase"],
                            overall,
                        )
                        calendar_state, email_state = agent_routes.visit_plan_children(
                            current, "default"
                        )
                        self.assertEqual(calendar_state["status"], "completed")
                        self.assertEqual(email_state["status"], "awaiting_confirmation")
                        if real_process_exit:
                            provider.create_event.assert_not_called()
                        else:
                            provider.create_event.assert_called_once()
                        provider.cancel_event.assert_not_called()
                        sender.send.assert_not_called()
                        return
                    recover_due_external_actions()
                    recover_due_external_actions()
                result = self.client.get(
                    endpoint.removesuffix("/advance"), headers=self.headers
                )
                self.assertIsNone(result.json()["next_action"])
                timeline_url = endpoint.removesuffix("/advance") + "/events"
                timeline = self.client.get(timeline_url, headers=self.headers).json()
                self.assertIn(
                    "RECOVERING", [event["phase"] for event in timeline["events"]]
                )
                self.assertEqual(timeline["events"][-1]["phase"], "SUCCESS")
                delta = self.client.get(
                    timeline_url,
                    headers=self.headers,
                    params={"after": timeline["last_sequence"] - 1},
                ).json()
                self.assertEqual(delta["events"], timeline["events"][-1:])
            elif race_workers:
                entered, release = Event(), Event()

                def create_event(*args):
                    entered.set()
                    if not release.wait(5):
                        raise AssertionError("Second worker did not reach the lease.")
                    return provider.create_event.return_value

                provider.create_event.side_effect = create_event
                with ThreadPoolExecutor(max_workers=2) as pool:
                    worker = pool.submit(recover_due_external_actions)
                    try:
                        self.assertTrue(entered.wait(5))
                        competitor = pool.submit(recover_due_external_actions)
                        competitor.result(timeout=5)
                        sender.send.assert_not_called()
                    finally:
                        release.set()
                    worker.result(timeout=5)
                result = self.client.get(plan_url, headers=self.headers)
            else:
                result = self.client.post(
                    endpoint, headers=self.headers, json={"confirmed": True}
                )
            self.assertEqual(
                result.json()["steps"],
                {
                    "report": "SUCCESS",
                    "calendar": calendar_status,
                    "email": mail_status,
                },
                result.text,
            )
            self.assertEqual(result.json()["status"], overall)
            self.assertEqual(
                self.client.post(
                    endpoint, headers=self.headers, json={"confirmed": True}
                ).json()["steps"],
                result.json()["steps"],
            )
            if real_process_exit:
                provider.create_event.assert_not_called()
            else:
                provider.create_event.assert_called_once()
            if calendar_status == "COMPENSATED":
                provider.cancel_event.assert_called_once()
            else:
                provider.cancel_event.assert_not_called()
                state = agent_routes.conversations.get(
                    email["conversation_id"], household_id="default"
                )
                self.assertEqual(
                    state["draft"]["message_id"],
                    agent_routes.summary_message_id(email["conversation_id"]),
                )
            sender.send.assert_called_once()

    def test_calendar_preparation_reuses_operation_and_detects_key_conflict(self):
        url = "/api/v1/agent/actions/calendar"
        headers = {**self.headers, "Idempotency-Key": "calendar-draft-repeat"}
        payload = {
            "message": "安排复诊",
            "pet_name": "DouDou",
            "starts_at": "2026-12-20T10:00:00+08:00",
        }
        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [
                pool.submit(self.client.post, url, headers=headers, json=payload)
                for _ in range(2)
            ]
            first, duplicate = [attempt.result() for attempt in attempts]
        self.assertEqual(first.status_code, 200)
        self.assertEqual(duplicate.status_code, 200)
        self.assertEqual(
            first.json()["conversation_id"], duplicate.json()["conversation_id"]
        )
        conflict = self.client.post(
            url, headers=headers, json={**payload, "duration_minutes": 45}
        )
        self.assertEqual(conflict.status_code, 409)

    def _mock_finalization_failure(self):
        original = agent_routes.conversations.transition_pending

        def fail_finalization(*args, **kwargs):
            if kwargs["expected_draft"].get("_external_receipt"):
                raise RuntimeError("simulated failure applying durable receipt")
            return original(*args, **kwargs)

        return patch.object(
            agent_routes.conversations,
            "transition_pending",
            side_effect=fail_finalization,
        )

    def test_calendar_reconciles_lost_receipt_by_event_id_and_compensates_once(self):
        calendar = agent_routes.GoogleCalendar(
            "fixture@example.com", "Test", "id", "secret", "refresh"
        )
        events = {}
        operations = []
        outbox = agent_routes.external_outbox

        def calendar_request(url, *, data=None, headers=None):
            if "oauth2" in url:
                return {"access_token": "fixture"}
            if url.endswith("freeBusy"):
                return {"calendars": {calendar.calendar_id: {"busy": []}}}
            if url.endswith("/events"):
                event = json.loads(data)
                events[event["id"]] = {
                    **event,
                    "status": "confirmed",
                    "htmlLink": "https://calendar.google.com/test",
                }
                operations.append("create")
                return events[event["id"]]
            if event := events.get(url.rsplit("/", 1)[1]):
                return event
            raise HTTPError(url, 404, "not found", {}, None)

        def delete(url, headers):
            events.pop(url.rsplit("/", 1)[1])
            operations.append("delete")

        with (
            patch.object(agent_routes, "configured_calendar", return_value=calendar),
            patch.object(
                agent_routes.GoogleCalendar, "_request", side_effect=calendar_request
            ),
            patch.object(
                agent_routes.GoogleCalendar, "_delete_event", side_effect=delete
            ),
        ):
            draft = self.client.post(
                "/api/v1/agent/actions/calendar",
                headers=self.headers,
                json={
                    "message": "安排复诊",
                    "pet_name": "DouDou",
                    "starts_at": "2030-12-20T10:00:00+08:00",
                },
            ).json()
            operation_id = draft["conversation_id"]
            path = f"/api/v1/agent/actions/{operation_id}/approve"
            with patch.object(
                outbox,
                "record",
                side_effect=RuntimeError("lost response before receipt"),
            ):
                self.assertEqual(
                    self.client.post(
                        path, headers=self.headers, json={"confirmed": True}
                    ).status_code,
                    409,
                )
            # Simulate a worker claiming the expired submission lease after restart.
            state = agent_routes.conversations.get(operation_id, household_id="default")
            agent_routes.conversations.transition_pending(
                operation_id,
                household_id="default",
                status=state["status"],
                expected_draft=state["draft"],
                draft=state["draft"],
                external_work_at=datetime.now(timezone.utc) - timedelta(seconds=1),
            )
            with self._mock_finalization_failure():
                recover_due_external_actions()
            state = agent_routes.conversations.get(operation_id, household_id="default")
            self.assertIn("_external_receipt", state["draft"])
            recover_due_external_actions()
            self.assertEqual(
                self.client.post(
                    path, headers=self.headers, json={"confirmed": True}
                ).json()["status"],
                "completed",
            )
            self.assertEqual(operations, ["create"])
            path = f"/api/v1/agent/actions/calendar/{operation_id}/compensate"
            with self._mock_finalization_failure(), self.assertRaises(RuntimeError):
                self.client.post(path, headers=self.headers, json={"confirmed": True})
            recover_due_external_actions()
            result = self.client.post(
                path, headers=self.headers, json={"confirmed": True}
            )
            self.assertEqual(result.json()["draft"]["calendar_outcome"], "compensated")
            self.assertEqual(result.json()["status"], "cancelled")
            self.assertEqual(operations, ["create", "delete"])

    def test_mail_worker_applies_saved_receipt_without_repeating_smtp(self):
        payload = {
            "recipient": "vet@example.com",
            "subject": "Visit",
            "body": "Attached.",
            "pdf_base64": self.valid_pdf_base64(),
            **self.summary_context(),
        }
        headers = {**self.headers, "Idempotency-Key": "email-recovery-fixture"}
        first = self.client.post(
            "/api/v1/agent/actions/summary-email", headers=headers, json=payload
        )
        second = self.client.post(
            "/api/v1/agent/actions/summary-email", headers=headers, json=payload
        )
        operation_id = first.json()["conversation_id"]
        self.assertEqual(second.json()["conversation_id"], operation_id)
        path = f"/api/v1/agent/actions/{operation_id}/approve"
        with patch.object(
            agent_routes.SummaryEmailSender, "for_household"
        ) as configured:
            configured.return_value.send.return_value = "<accepted@test>"
            with self._mock_finalization_failure():
                failed = self.client.post(
                    path, headers=self.headers, json={"confirmed": True}
                )
            self.assertEqual(failed.status_code, 409)
            recover_due_external_actions()
            approved = self.client.post(
                path, headers=self.headers, json={"confirmed": True}
            )
            self.assertEqual(approved.json()["draft"]["delivery_status"], "accepted")
            self.assertNotIn("_external_receipt", approved.json()["draft"])
            configured.return_value.send.assert_called_once()

    def test_expired_smtp_submission_becomes_unknown_and_is_reconciled_manually(self):
        draft = self.client.post(
            "/api/v1/agent/actions/summary-email",
            headers=self.headers,
            json={
                "recipient": "vet@example.com",
                "subject": "Visit",
                "body": "Attached.",
                "pdf_base64": self.valid_pdf_base64(),
                **self.summary_context(),
            },
        ).json()
        operation_id = draft["conversation_id"]
        path = f"/api/v1/agent/actions/{operation_id}/approve"
        with patch.object(
            agent_routes.SummaryEmailSender, "for_household"
        ) as configured:
            with patch.object(
                agent_routes.external_outbox,
                "record",
                side_effect=RuntimeError("process stopped"),
            ):
                self.assertEqual(
                    self.client.post(
                        path, headers=self.headers, json={"confirmed": True}
                    ).status_code,
                    409,
                )
            state = agent_routes.conversations.get(operation_id, household_id="default")
            agent_routes.conversations.transition_pending(
                operation_id,
                household_id="default",
                status=state["status"],
                expected_draft=state["draft"],
                draft=state["draft"],
                external_work_at=datetime.now(timezone.utc) - timedelta(seconds=1),
            )
            recover_due_external_actions()
            self.assertEqual(
                self.client.post(
                    path, headers=self.headers, json={"confirmed": True}
                ).json()["draft"]["delivery_status"],
                "unknown",
            )
            reconcile = f"/api/v1/agent/actions/summary-email/{operation_id}/reconcile"
            response = self.client.post(
                reconcile, headers=self.headers, json={"outcome": "confirmed_sent"}
            )
            self.assertEqual(
                response.json()["draft"]["delivery_status"], "confirmed_sent"
            )
            conflict = self.client.post(
                reconcile, headers=self.headers, json={"outcome": "confirmed_not_sent"}
            )
            self.assertEqual(conflict.status_code, 409)
            configured.return_value.send.assert_called_once()

    def test_prepare_and_approve_resume_the_graph_once(self) -> None:
        prepared_response = self.client.post(
            "/api/v1/agent/actions",
            headers=self.headers,
            json={"message": self.message()},
        )
        self.assertEqual(prepared_response.status_code, 200)
        prepared = prepared_response.json()
        self.assertEqual(prepared["status"], "awaiting_confirmation")
        self.assertEqual(self.care_events(), [])

        path = f"/api/v1/agent/actions/{prepared['conversation_id']}/approve"
        approved_response = self.client.post(
            path, headers=self.headers, json={"confirmed": True}
        )
        repeated_response = self.client.post(
            path, headers=self.headers, json={"confirmed": True}
        )

        self.assertEqual(approved_response.status_code, 200)
        self.assertEqual(repeated_response.status_code, 200)
        approved = approved_response.json()
        repeated = repeated_response.json()
        self.assertEqual(approved["status"], "completed")
        self.assertEqual(approved["care_event_id"], repeated["care_event_id"])
        self.assertEqual(len(self.care_events()), 1)

        other_household = self.client.post(
            path,
            headers={"X-API-Key": "test-other-household-key"},
            json={"confirmed": True},
        )
        self.assertEqual(other_household.status_code, 404)

    def test_reject_resume_is_idempotent_and_never_writes(self) -> None:
        prepared = self.client.post(
            "/api/v1/agent/actions",
            headers=self.headers,
            json={"message": self.message()},
        ).json()
        path = f"/api/v1/agent/actions/{prepared['conversation_id']}/reject"

        rejected = self.client.post(path, headers=self.headers)
        repeated = self.client.post(path, headers=self.headers)

        self.assertEqual(rejected.status_code, 200)
        self.assertEqual(repeated.status_code, 200)
        self.assertEqual(rejected.json()["status"], "cancelled")
        self.assertEqual(repeated.json()["status"], "cancelled")
        self.assertEqual(self.care_events(), [])

    def test_pre_migration_pending_draft_is_attached_before_approval(self) -> None:
        conversation_id = "legacy-pending-action"
        prepared = self.service.handle(
            self.message(), conversation_id, household_id="default"
        )
        self.assertEqual(prepared["status"], "awaiting_confirmation")

        approved = self.client.post(
            f"/api/v1/agent/actions/{conversation_id}/approve",
            headers=self.headers,
            json={"confirmed": True},
        )

        self.assertEqual(approved.status_code, 200)
        self.assertEqual(approved.json()["status"], "completed")
        self.assertEqual(len(self.care_events()), 1)

    def test_legacy_chat_clarification_arms_and_resumes_the_care_graph(self) -> None:
        collecting = self.client.post(
            "/api/v1/chat",
            headers=self.headers,
            json={"message": "帮DouDou记录今天喂了一包猫粮"},
        ).json()
        self.assertEqual(collecting["status"], "collecting")

        conversation_id = collecting["conversation_id"]
        pending = self.client.post(
            "/api/v1/chat",
            headers=self.headers,
            json={
                "message": "时间是2026-12-10T18:30:00+08:00",
                "conversation_id": conversation_id,
            },
        ).json()
        self.assertEqual(pending["status"], "awaiting_confirmation")
        saver = SQLAlchemyCheckpointSaver(household_id="default")
        self.assertEqual(
            saver.thread_status(f"care-action:{conversation_id}"), "paused"
        )
        self.assertEqual(self.care_events(), [])

        blocked = self.client.post(
            "/api/v1/chat",
            headers=self.headers,
            json={
                "message": "确认保存",
                "conversation_id": conversation_id,
                "draft_only": True,
            },
        ).json()
        self.assertEqual(blocked["status"], "awaiting_confirmation")
        self.assertEqual(self.care_events(), [])

        completed = self.client.post(
            "/api/v1/chat",
            headers=self.headers,
            json={"message": "确认保存", "conversation_id": conversation_id},
        ).json()
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(
            saver.thread_status(f"care-action:{conversation_id}"), "completed"
        )
        self.assertEqual(len(self.care_events()), 1)

    def test_calendar_approval_is_durable_idempotent_and_downloadable(self) -> None:
        prepared_response = self.client.post(
            "/api/v1/agent/actions/calendar",
            headers=self.headers,
            json={
                "message": "安排复诊",
                "pet_name": "DouDou",
                "starts_at": "2026-12-20T10:00:00+08:00",
                "duration_minutes": 45,
                "reminder_minutes": 60,
            },
        )
        self.assertEqual(prepared_response.status_code, 200)
        prepared = prepared_response.json()
        self.assertEqual(prepared["status"], "awaiting_confirmation")

        path = f"/api/v1/agent/actions/{prepared['conversation_id']}/approve"
        approved = self.client.post(
            path, headers=self.headers, json={"confirmed": True}
        )
        repeated = self.client.post(
            path, headers=self.headers, json={"confirmed": True}
        )
        rejected = self.client.post(
            f"/api/v1/agent/actions/{prepared['conversation_id']}/reject",
            headers=self.headers,
        )
        calendar_file = self.client.get(
            f"/api/v1/agent/actions/calendar/{prepared['conversation_id']}/event.ics",
            headers=self.headers,
        )

        self.assertEqual(approved.status_code, 200)
        self.assertEqual(repeated.status_code, 200)
        self.assertEqual(approved.json(), repeated.json())
        self.assertEqual(approved.json()["status"], "completed")
        self.assertEqual(
            approved.json()["draft"]["event_id"], prepared["conversation_id"]
        )
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(calendar_file.status_code, 200)
        self.assertIn("BEGIN:VCALENDAR", calendar_file.text)

    def test_google_calendar_failure_resumes_the_claimed_approval(self) -> None:
        class FlakyCalendar:
            calendar_id = "petcare-test-calendar@example.com"
            name = "PetCare Test Calendar"

            def __init__(self) -> None:
                self.calls = 0

            def create_event(self, operation_id: str, draft: dict) -> dict:
                self.calls += 1
                if self.calls == 1:
                    raise agent_routes.GoogleCalendarError("temporary calendar failure")
                return {
                    "event_id": operation_id.replace("-", ""),
                    "external_calendar_url": "https://calendar.google.com/test",
                }

        calendar = FlakyCalendar()
        with patch.object(agent_routes, "configured_calendar", return_value=calendar):
            prepared = self.client.post(
                "/api/v1/agent/actions/calendar",
                headers=self.headers,
                json={
                    "message": "安排复诊",
                    "pet_name": "DouDou",
                    "starts_at": "2026-12-20T10:00:00+08:00",
                    "duration_minutes": 30,
                    "reminder_minutes": 60,
                },
            ).json()
            path = f"/api/v1/agent/actions/{prepared['conversation_id']}/approve"
            failed = self.client.post(
                path, headers=self.headers, json={"confirmed": True}
            )
            approved = self.client.post(
                path, headers=self.headers, json={"confirmed": True}
            )
            repeated = self.client.post(
                path, headers=self.headers, json={"confirmed": True}
            )

        self.assertEqual(failed.status_code, 502)
        self.assertEqual(approved.status_code, 200)
        self.assertEqual(repeated.status_code, 200)
        self.assertEqual(approved.json(), repeated.json())
        self.assertEqual(approved.json()["status"], "completed")
        self.assertEqual(calendar.calls, 2)

    def test_google_calendar_conflict_closes_approval_without_an_event(self) -> None:
        with patch.object(agent_routes, "configured_calendar") as configured:
            provider = configured.return_value
            provider.name = "PetCare Test Calendar"
            provider.calendar_id = "petcare@example.com"
            provider.create_event.side_effect = agent_routes.CalendarTimeConflict(
                "busy"
            )
            prepared = self.client.post(
                "/api/v1/agent/actions/calendar",
                headers=self.headers,
                json={
                    "message": "安排复诊",
                    "pet_name": "DouDou",
                    "starts_at": "2026-12-20T10:00:00+08:00",
                },
            )
            self.assertEqual(prepared.status_code, 200, prepared.text)
            operation = prepared.json()["conversation_id"]
            path = f"/api/v1/agent/actions/{operation}/approve"
            resolved = self.client.post(
                path, headers=self.headers, json={"confirmed": True}
            )
            repeated = self.client.post(
                path, headers=self.headers, json={"confirmed": True}
            )
            provider.create_event.assert_called_once()
        self.assertEqual(resolved.status_code, 200, resolved.text)
        self.assertEqual(repeated.json(), resolved.json())
        self.assertEqual(resolved.json()["status"], "cancelled")
        self.assertEqual(resolved.json()["draft"]["calendar_outcome"], "time_conflict")
        self.assertNotIn("event_id", resolved.json()["draft"])

    def test_summary_updated_after_preview_cancels_email_approval(self) -> None:
        prepared = self.client.post(
            "/api/v1/agent/actions/summary-email",
            headers=self.headers,
            json={
                "recipient": "vet@example.com",
                "subject": "Visit summary",
                "body": "Attached.",
                "pdf_base64": self.valid_pdf_base64(),
                **self.summary_context(),
            },
        )
        self.assertEqual(prepared.status_code, 200, prepared.text)
        created = self.client.post(
            "/api/v1/care-events",
            headers=self.headers,
            json={
                "pet_name": "DouDou",
                "event_type": "feeding",
                "occurred_at": "2026-12-01T18:00:00+08:00",
                "description": "喂食",
                "quantity": "半包",
            },
        )
        self.assertEqual(created.status_code, 201, created.text)
        operation = prepared.json()["conversation_id"]
        with patch.object(agent_routes.SummaryEmailSender, "for_household") as sender:
            response = self.client.post(
                f"/api/v1/agent/actions/{operation}/approve",
                headers=self.headers,
                json={"confirmed": True},
            )
            sender.assert_not_called()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "cancelled")
        self.assertEqual(response.json()["draft"]["email_outcome"], "stale_summary")
        self.assertNotIn("attachment_url", response.json()["draft"])

    def test_email_can_retry_configuration_without_copying_pdf_to_graph(self) -> None:
        pdf_base64 = self.valid_pdf_base64()
        prepared_response = self.client.post(
            "/api/v1/agent/actions/summary-email",
            headers=self.headers,
            json={
                "recipient": "vet@example.com",
                "subject": "DouDou visit summary",
                "body": "Please review the attached summary.",
                "pdf_base64": pdf_base64,
                **self.summary_context(),
            },
        )
        self.assertEqual(prepared_response.status_code, 200)
        prepared = prepared_response.json()
        self.assertNotIn("pdf_base64", prepared["draft"])
        graph = agent_routes.external_action_graph("default", agent_routes.EMAIL_ACTION)
        snapshot = graph.graph.get_state(graph._config(prepared["conversation_id"]))
        self.assertNotIn("pdf_base64", snapshot.values["result"]["draft"])

        path = f"/api/v1/agent/actions/{prepared['conversation_id']}/approve"
        not_configured = self.client.post(
            path, headers=self.headers, json={"confirmed": True}
        )
        self.assertEqual(not_configured.status_code, 503)

        class FakeSender:
            def __init__(self) -> None:
                self.calls = 0

            def send(self, draft: dict, operation_id: str) -> str:
                self.calls += 1
                self.last_pdf = draft["pdf_base64"]
                return f"<{operation_id}@example.com>"

        sender = FakeSender()
        with patch.object(
            agent_routes.SummaryEmailSender,
            "for_household",
            return_value=sender,
        ):
            approved = self.client.post(
                path, headers=self.headers, json={"confirmed": True}
            )
            repeated = self.client.post(
                path, headers=self.headers, json={"confirmed": True}
            )

        self.assertEqual(approved.status_code, 200)
        self.assertEqual(repeated.status_code, 200)
        self.assertEqual(approved.json(), repeated.json())
        self.assertEqual(approved.json()["draft"]["delivery_status"], "accepted")
        self.assertNotIn("pdf_base64", approved.json()["draft"])
        self.assertEqual(sender.calls, 1)
        self.assertEqual(sender.last_pdf, pdf_base64)

    def test_definitely_unsent_email_keeps_attachment_and_requires_new_approval(self):
        prepared = self.client.post(
            "/api/v1/agent/actions/summary-email",
            headers=self.headers,
            json={
                "recipient": "vet@example.com",
                "subject": "Visit summary",
                "body": "Attached.",
                "pdf_base64": self.valid_pdf_base64(),
                **self.summary_context(),
            },
        ).json()
        path = f"/api/v1/agent/actions/{prepared['conversation_id']}/approve"
        with patch.object(
            agent_routes.SummaryEmailSender, "for_household"
        ) as configured:
            sender = configured.return_value
            sender.send.side_effect = [
                agent_routes.EmailNotSubmitted("offline"),
                "<accepted@test>",
            ]
            failed = self.client.post(
                path, headers=self.headers, json={"confirmed": True}
            )
            self.assertEqual(failed.status_code, 503)
            self.assertEqual(sender.send.call_count, 1)
            attachment = self.client.get(
                prepared["draft"]["attachment_url"], headers=self.headers
            )
            self.assertEqual(attachment.status_code, 200)
            accepted = self.client.post(
                path, headers=self.headers, json={"confirmed": True}
            )
            self.assertEqual(accepted.json()["draft"]["delivery_status"], "accepted")
            self.assertEqual(sender.send.call_count, 2)

    def test_unknown_email_delivery_is_not_retried(self) -> None:
        prepared = self.client.post(
            "/api/v1/agent/actions/summary-email",
            headers=self.headers,
            json={
                "recipient": "vet@example.com",
                "subject": "Visit summary",
                "body": "Attached.",
                "pdf_base64": self.valid_pdf_base64(),
                **self.summary_context(),
            },
        ).json()

        class UnknownSender:
            def __init__(self) -> None:
                self.calls = 0

            def send(self, draft: dict, operation_id: str) -> str:
                self.calls += 1
                raise OSError("simulated uncertain SMTP outcome")

        sender = UnknownSender()
        path = f"/api/v1/agent/actions/{prepared['conversation_id']}/approve"
        with patch.object(
            agent_routes.SummaryEmailSender,
            "for_household",
            return_value=sender,
        ):
            first = self.client.post(
                path, headers=self.headers, json={"confirmed": True}
            )
            repeated = self.client.post(
                path, headers=self.headers, json={"confirmed": True}
            )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(repeated.status_code, 200)
        self.assertEqual(first.json()["draft"]["delivery_status"], "unknown")
        self.assertEqual(first.json(), repeated.json())
        self.assertEqual(sender.calls, 1)

    def test_summary_email_rejects_pdf_bound_to_different_records(self) -> None:
        context = self.summary_context()
        context["summary_manifest_sha256"] = "0" * 64
        response = self.client.post(
            "/api/v1/agent/actions/summary-email",
            headers=self.headers,
            json={
                "recipient": "vet@example.com",
                "subject": "Visit summary",
                "body": "Attached.",
                "pdf_base64": self.valid_pdf_base64(),
                **context,
            },
        )
        self.assertEqual(response.status_code, 409)
        self.assertIn("重新生成摘要", response.json()["detail"])

    def test_summary_email_rejects_pdf_with_a_different_embedded_manifest(self) -> None:
        output = BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=595, height=842)
        writer.add_metadata({"/PetCareManifest": "0" * 64})
        writer.write(output)
        response = self.client.post(
            "/api/v1/agent/actions/summary-email",
            headers=self.headers,
            json={
                "recipient": "vet@example.com",
                "subject": "Visit summary",
                "body": "Attached.",
                "pdf_base64": base64.b64encode(output.getvalue()).decode(),
                **self.summary_context(),
            },
        )
        self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main()


@pytest.mark.parametrize("caller", ["foreign", "revoked"])
@pytest.mark.parametrize(
    "surface", ["status", "timeline", "advance", "child_approval", "attachment"]
)
@pytest.mark.parametrize(
    "workflow", ["rejected_email", "lost_receipt", "worker_restart", "changed_summary"]
)
def test_visit_plan_permission_and_recovery_matrix(caller, surface, workflow):
    case = AgentActionGraphAPITests()
    scenarios = {
        "rejected_email": (
            (
                agent_routes.EmailNotSubmitted("rejected"),
                "COMPENSATED",
                "FAILED",
                "PARTIAL_SUCCESS",
            ),
            {},
        ),
        "lost_receipt": (
            (TimeoutError("reply lost"), "SUCCESS", "UNKNOWN", "NEEDS_REVIEW"),
            {},
        ),
        "worker_restart": (
            (None, "SUCCESS", "SUCCESS", "SUCCESS"),
            {"interrupt_after_calendar": True},
        ),
        "changed_summary": (
            (None, "SKIPPED", "FAILED", "PARTIAL_SUCCESS"),
            {"change_summary": True},
        ),
    }
    args, options = scenarios[workflow]
    case.setUp()
    try:
        case._assert_visit_plan_after_email_failure(
            *args, **options, permission_probe=(caller, surface)
        )
    finally:
        case.tearDown()
