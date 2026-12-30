import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from backend.app.workers import reminder_worker
from backend.app.workers.worker_status import heartbeat_is_healthy, write_heartbeat


class StopAfterOnePoll(Exception):
    pass


class PushFailure(Exception):
    def __init__(self, message: str, *, status_code: int) -> None:
        super().__init__(message)
        self.response = SimpleNamespace(status_code=status_code)


class ReminderWorkerMonitoringTests(unittest.TestCase):
    def test_fresh_ok_and_idle_heartbeats_are_healthy(self) -> None:
        with TemporaryDirectory() as directory:
            heartbeat = Path(directory) / "heartbeat.json"
            with patch.dict(
                "os.environ", {"PETCARE_WORKER_HEARTBEAT_PATH": str(heartbeat)}
            ):
                for status in ("ok", "idle"):
                    write_heartbeat({"status": status})
                    self.assertTrue(heartbeat_is_healthy(max_age_seconds=30))

    def test_stale_error_missing_and_malformed_heartbeats_are_unhealthy(self) -> None:
        with TemporaryDirectory() as directory:
            heartbeat = Path(directory) / "heartbeat.json"
            with patch.dict(
                "os.environ", {"PETCARE_WORKER_HEARTBEAT_PATH": str(heartbeat)}
            ):
                self.assertFalse(heartbeat_is_healthy())

                heartbeat.write_text("{not json", encoding="utf-8")
                self.assertFalse(heartbeat_is_healthy())

                write_heartbeat({"status": "error"})
                self.assertFalse(heartbeat_is_healthy())

                heartbeat.write_text(
                    json.dumps(
                        {
                            "status": "ok",
                            "updated_at": (
                                datetime.now(timezone.utc) - timedelta(minutes=2)
                            ).isoformat(),
                        }
                    ),
                    encoding="utf-8",
                )
                self.assertFalse(heartbeat_is_healthy(max_age_seconds=30))

    def test_poll_logs_and_heartbeat_include_delivery_and_retry_counts(self) -> None:
        async def stop_after_poll(_seconds: int) -> None:
            raise StopAfterOnePoll

        outcome = {
            "result": "failed",
            "successful_subscriptions": 0,
            "failed_subscriptions": 1,
            "retry_scheduled": True,
        }
        with TemporaryDirectory() as directory:
            heartbeat = Path(directory) / "heartbeat.json"
            with (
                patch.dict(
                    "os.environ", {"PETCARE_WORKER_HEARTBEAT_PATH": str(heartbeat)}
                ),
                patch.object(reminder_worker, "vapid_configured", return_value=True),
                patch.object(
                    reminder_worker.repository,
                    "claim_due",
                    return_value=[{"id": "reminder-1"}],
                ),
                patch.object(
                    reminder_worker, "_deliver", new=AsyncMock(return_value=outcome)
                ),
                patch.object(reminder_worker.asyncio, "sleep", new=stop_after_poll),
                self.assertLogs(reminder_worker.logger, level=logging.INFO) as captured,
            ):
                with self.assertRaises(StopAfterOnePoll):
                    asyncio.run(reminder_worker.run_reminder_worker(poll_seconds=5))

            events = [json.loads(record.getMessage()) for record in captured.records]
            poll_event = next(
                event for event in events if event["event"] == "reminder_worker_poll"
            )
            self.assertEqual(poll_event["status"], "ok")
            self.assertEqual(poll_event["claimed_count"], 1)
            self.assertEqual(poll_event["claimed_total"], 1)
            self.assertEqual(poll_event["delivery_failure_total"], 1)
            self.assertEqual(poll_event["retry_scheduled_total"], 1)

            snapshot = json.loads(heartbeat.read_text(encoding="utf-8"))
            self.assertEqual(snapshot["last_claimed_count"], 1)
            self.assertEqual(snapshot["last_delivery_result"], "failed")
            self.assertTrue(snapshot["last_retry_scheduled"])

    def test_failed_delivery_logs_retry_without_secrets_or_subscription_endpoint(
        self,
    ) -> None:
        secret = "private-push-token-123"
        endpoint = "https://push.example/private-endpoint"
        subscription = {
            "endpoint": endpoint,
            "subscription_json": json.dumps({"auth": secret}),
        }
        reminder = {
            "id": "reminder-2",
            "household_id": "household-1",
            "due_at": "2026-12-14T15:00:00+00:00",
            "delivery_attempts": 1,
        }

        with (
            patch.object(
                reminder_worker.repository,
                "push_subscriptions",
                return_value=[subscription],
            ),
            patch.object(reminder_worker.repository, "mark_delivery"),
            patch.object(
                reminder_worker,
                "_send",
                side_effect=PushFailure(
                    f"failed for {endpoint} with {secret}", status_code=503
                ),
            ),
            self.assertLogs(reminder_worker.logger, level=logging.WARNING) as captured,
        ):
            outcome = asyncio.run(reminder_worker._deliver(reminder))

        self.assertEqual(outcome["result"], "failed")
        self.assertEqual(outcome["failed_subscriptions"], 1)
        self.assertTrue(outcome["retry_scheduled"])

        log_text = "\n".join(record.getMessage() for record in captured.records)
        self.assertNotIn(secret, log_text)
        self.assertNotIn(endpoint, log_text)
        events = [json.loads(record.getMessage()) for record in captured.records]
        delivery_event = next(
            event for event in events if event["event"] == "reminder_delivery_attempt"
        )
        self.assertEqual(delivery_event["failed_subscriptions"], 1)
        self.assertTrue(delivery_event["retry_scheduled"])


class ReminderWorkerRecoveryTests(unittest.TestCase):
    def test_poll_failure_backoff_grows_exponentially_and_is_bounded(self) -> None:
        self.assertEqual(
            [reminder_worker.poll_failure_backoff_seconds(count) for count in range(7)],
            [0, 5, 10, 20, 30, 30, 30],
        )

    def test_successful_poll_resets_consecutive_failures_and_backoff(self) -> None:
        sleep_calls: list[int] = []

        async def stop_after_recovery(seconds: int) -> None:
            sleep_calls.append(seconds)
            if len(sleep_calls) == 2:
                raise StopAfterOnePoll

        with TemporaryDirectory() as directory:
            heartbeat = Path(directory) / "heartbeat.json"
            with (
                patch.dict(
                    "os.environ", {"PETCARE_WORKER_HEARTBEAT_PATH": str(heartbeat)}
                ),
                patch.object(reminder_worker, "vapid_configured", return_value=True),
                patch.object(
                    reminder_worker.repository,
                    "claim_due",
                    side_effect=[RuntimeError("database unavailable"), []],
                ),
                patch.object(reminder_worker.asyncio, "sleep", new=stop_after_recovery),
                self.assertLogs(reminder_worker.logger, level=logging.INFO) as captured,
            ):
                with self.assertRaises(StopAfterOnePoll):
                    asyncio.run(reminder_worker.run_reminder_worker(poll_seconds=7))

            self.assertEqual(sleep_calls, [5, 7])
            poll_events = [
                json.loads(record.getMessage())
                for record in captured.records
                if '"event":"reminder_worker_poll"' in record.getMessage()
            ]
            self.assertEqual(len(poll_events), 2)
            self.assertEqual(poll_events[0]["consecutive_poll_failures"], 1)
            self.assertEqual(poll_events[0]["backoff_seconds"], 5)
            self.assertEqual(poll_events[1]["consecutive_poll_failures"], 0)
            self.assertEqual(poll_events[1]["backoff_seconds"], 0)

            snapshot = json.loads(heartbeat.read_text(encoding="utf-8"))
            self.assertEqual(snapshot["status"], "ok")
            self.assertEqual(snapshot["consecutive_poll_failures"], 0)
            self.assertEqual(snapshot["poll_backoff_seconds"], 0)

    def test_standalone_worker_exits_after_consecutive_poll_failure_threshold(
        self,
    ) -> None:
        sleep_calls: list[int] = []

        async def record_backoff(seconds: int) -> None:
            sleep_calls.append(seconds)

        with TemporaryDirectory() as directory:
            heartbeat = Path(directory) / "heartbeat.json"
            with (
                patch.dict(
                    "os.environ", {"PETCARE_WORKER_HEARTBEAT_PATH": str(heartbeat)}
                ),
                patch.object(reminder_worker, "vapid_configured", return_value=True),
                patch.object(
                    reminder_worker.repository,
                    "claim_due",
                    side_effect=RuntimeError("database unavailable"),
                ),
                patch.object(reminder_worker.asyncio, "sleep", new=record_backoff),
                self.assertLogs(reminder_worker.logger, level=logging.INFO) as captured,
            ):
                with self.assertRaises(reminder_worker.PollFailureThresholdExceeded):
                    asyncio.run(
                        reminder_worker.run_reminder_worker(
                            poll_seconds=7, exit_on_failure_threshold=True
                        )
                    )

            self.assertEqual(sleep_calls, [5, 10, 20, 30])
            events = [json.loads(record.getMessage()) for record in captured.records]
            stop_event = next(
                event
                for event in events
                if event["event"] == "reminder_worker_stopping"
            )
            self.assertEqual(
                stop_event["consecutive_failures"],
                reminder_worker.MAX_CONSECUTIVE_POLL_FAILURES,
            )
            snapshot = json.loads(heartbeat.read_text(encoding="utf-8"))
            self.assertEqual(snapshot["status"], "error")
            self.assertEqual(
                snapshot["consecutive_poll_failures"],
                reminder_worker.MAX_CONSECUTIVE_POLL_FAILURES,
            )


class ReminderWorkerDatabaseStartupTests(unittest.TestCase):
    def test_postgresql_worker_does_not_synchronize_households(self) -> None:
        engine = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
        with (
            patch.object(reminder_worker, "repository_engine", return_value=engine),
            patch.object(reminder_worker, "initialize_database") as initialize,
        ):
            reminder_worker.initialize_worker_database()

        initialize.assert_not_called()

    def test_sqlite_worker_initializes_its_local_database(self) -> None:
        engine = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))
        with (
            patch.object(reminder_worker, "repository_engine", return_value=engine),
            patch.object(reminder_worker, "initialize_database") as initialize,
        ):
            reminder_worker.initialize_worker_database()

        initialize.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
