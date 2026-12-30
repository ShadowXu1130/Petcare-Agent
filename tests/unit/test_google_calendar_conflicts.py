import unittest
from urllib.error import HTTPError
from unittest.mock import patch

from backend.app.services.google_calendar import GoogleCalendar, GoogleCalendarError


class GoogleCalendarConflictTests(unittest.TestCase):
    def test_provider_error_does_not_allow_creation(self) -> None:
        calendar = GoogleCalendar(
            calendar_id="petcare@example.com",
            name="PetCare",
            client_id="client",
            client_secret="secret",
            refresh_token="refresh",
        )
        with patch.object(
            GoogleCalendar,
            "_request",
            side_effect=[
                {"access_token": "token"},
                HTTPError("https://example.test", 404, "missing", {}, None),
                {
                    "calendars": {
                        calendar.calendar_id: {"errors": [{"reason": "notFound"}]}
                    }
                },
            ],
        ) as request:
            with self.assertRaisesRegex(GoogleCalendarError, "无法核实"):
                calendar.create_event(
                    "c5deba87-16cc-4c18-8966-8b4cf0431401",
                    {
                        "starts_at": "2026-12-20T10:00:00+08:00",
                        "duration_minutes": 30,
                        "reminder_minutes": 60,
                        "title": "DouDou · 复诊",
                    },
                )
        self.assertEqual(request.call_count, 3)

    def test_busy_window_blocks_event_creation(self) -> None:
        calendar = GoogleCalendar(
            calendar_id="petcare@example.com",
            name="PetCare",
            client_id="client",
            client_secret="secret",
            refresh_token="refresh",
        )
        not_found = HTTPError("https://example.test", 404, "missing", {}, None)
        with patch.object(
            GoogleCalendar,
            "_request",
            side_effect=[
                {"access_token": "token"},
                not_found,
                {
                    "calendars": {
                        "petcare@example.com": {
                            "busy": [
                                {
                                    "start": "2026-12-20T10:00:00+08:00",
                                    "end": "2026-12-20T10:30:00+08:00",
                                }
                            ]
                        }
                    }
                },
            ],
        ) as request:
            with self.assertRaisesRegex(GoogleCalendarError, "冲突"):
                calendar.create_event(
                    "c5deba87-16cc-4c18-8966-8b4cf0431401",
                    {
                        "starts_at": "2026-12-20T10:00:00+08:00",
                        "duration_minutes": 30,
                        "reminder_minutes": 60,
                        "title": "DouDou · 复诊",
                    },
                )
        self.assertEqual(request.call_count, 3)


if __name__ == "__main__":
    unittest.main()


def test_existing_event_with_modified_details_is_not_treated_as_approved():
    from unittest.mock import patch
    from uuid import uuid4

    import pytest

    from backend.app.services.google_calendar import (
        CalendarContentsConflict,
        GoogleCalendar,
    )

    operation = str(uuid4())
    provider = GoogleCalendar(
        "calendar@example.com", "Fixture", "id", "secret", "refresh"
    )
    approved = {
        "starts_at": "2031-01-01T10:00:00+08:00",
        "duration_minutes": 30,
        "title": "复诊",
        "reminder_minutes": None,
    }
    existing = {
        "id": operation.replace("-", ""),
        "status": "confirmed",
        "summary": "复诊",
        "start": {"dateTime": "2031-01-01T03:00:00Z"},
        "end": {"dateTime": "2031-01-01T03:30:00Z"},
        "reminders": {"useDefault": False},
        "extendedProperties": {"private": {"petcareOperationId": operation}},
        "htmlLink": "https://calendar.google.com/fixture",
    }
    with patch.object(
        GoogleCalendar, "_request", side_effect=[{"access_token": "test"}, existing]
    ) as request:
        with pytest.raises(CalendarContentsConflict):
            provider.create_event(operation, approved)
    assert request.call_count == 2
