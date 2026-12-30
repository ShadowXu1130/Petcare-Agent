from unittest import TestCase
from unittest.mock import Mock
from uuid import UUID

from backend.app.services.google_calendar import GoogleCalendarError
from scripts.evaluate_calendar_delivery import verify_calendar


class CalendarDeliveryEvaluationTests(TestCase):
    def test_read_only_and_failed_preflight_never_attempt_a_write(self):
        provider = Mock()
        provider.reconcile_event.return_value = None
        self.assertTrue(verify_calendar(provider)["passed"])
        provider.reconcile_event.side_effect = GoogleCalendarError("fixture failure")
        self.assertFalse(verify_calendar(provider, create_event=True)["passed"])
        provider.create_event.assert_not_called()
        provider.cancel_event.assert_not_called()

    def test_replays_same_event_and_confirms_cleanup(self):
        provider = Mock()
        provider.create_event.side_effect = lambda operation, draft: {
            "event_id": UUID(operation).hex
        }
        provider.reconcile_event.side_effect = lambda operation, draft: (
            {"event_id": UUID(operation).hex} if provider.create_event.called else None
        )
        provider._find_event.return_value = {"status": "cancelled"}
        report = verify_calendar(provider, create_event=True)
        self.assertTrue(report["passed"])
        self.assertEqual(provider.create_event.call_count, 2)
        self.assertEqual(
            provider.create_event.call_args_list[0],
            provider.create_event.call_args_list[1],
        )
        provider.cancel_event.assert_called_once_with(
            *provider.create_event.call_args.args
        )

    def test_ambiguous_write_failure_still_attempts_cleanup(self):
        provider = Mock()
        provider.reconcile_event.return_value = None
        provider.create_event.side_effect = GoogleCalendarError("fixture lost receipt")
        provider.cancel_event.side_effect = GoogleCalendarError(
            "fixture cleanup failure"
        )
        report = verify_calendar(provider, create_event=True)
        self.assertFalse(report["passed"])
        self.assertFalse(report["cleanup_verified"])
        self.assertEqual(
            provider.cancel_event.call_args.args[0], report["operation_id_for_cleanup"]
        )
