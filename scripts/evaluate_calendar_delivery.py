"""Verify the configured calendar and optionally exercise a synthetic event."""

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
from urllib.error import HTTPError
from uuid import UUID, uuid4

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app.services.google_calendar import GoogleCalendar, GoogleCalendarError


OAUTH_ERRORS = {
    "invalid_grant",
    "invalid_client",
    "invalid_scope",
    "unauthorized_client",
}


def error_details(exc):
    result = {"error": type(exc).__name__}
    cause = exc.__cause__
    if isinstance(cause, HTTPError):
        result["http_status"] = cause.code
        if cause.code == 400:
            try:
                code = json.loads(cause.read(4096)).get("error")
            except (ValueError, OSError, AttributeError):
                return result
            if isinstance(code, str) and code in OAUTH_ERRORS:
                result["oauth_error"] = code
    return result


def verify_calendar(provider, *, create_event=False):
    operation_id = str(uuid4())
    report = {"mode": "write_and_cleanup" if create_event else "read_only"}
    start = (datetime.now(timezone.utc) + timedelta(days=7)).replace(
        second=0, microsecond=0
    )
    draft = {
        "title": "PetCare integration test",
        "starts_at": start.isoformat(),
        "duration_minutes": 5,
        "reminder_minutes": None,
    }
    write_attempted = False
    try:
        report["unused_test_id_verified"] = (
            provider.reconcile_event(operation_id, draft) is None
        )
        if not report["unused_test_id_verified"]:
            report["passed"] = False
            return report
        if not create_event:
            report["passed"] = True
            return report
        write_attempted = True
        receipt = provider.create_event(operation_id, draft)
        replay = provider.create_event(operation_id, draft)
        persisted = provider.reconcile_event(operation_id, draft)
        report["same_event_on_replay"] = (
            receipt == replay == persisted
            and receipt.get("event_id") == UUID(operation_id).hex
        )
    except GoogleCalendarError as exc:
        report.update(error_details(exc))
    finally:
        if write_attempted:
            # A failed response may follow a successful write. Always reconcile
            # the generated ID and let the provider verify ownership before delete.
            try:
                provider.cancel_event(operation_id, draft)
                headers = provider._headers()
                try:
                    after = provider._find_event(UUID(operation_id).hex, headers)
                except HTTPError as exc:
                    if exc.code != 410:
                        raise
                    after = None
                report["cleanup_verified"] = (
                    after is None or after.get("status") == "cancelled"
                )
            except (
                GoogleCalendarError,
                OSError,
                KeyError,
                ValueError,
                TypeError,
            ) as exc:
                report["cleanup_verified"] = False
                report["cleanup_error"] = error_details(exc)
            if not report["cleanup_verified"]:
                report["operation_id_for_cleanup"] = operation_id
    report["passed"] = (
        "error" not in report
        and report.get("same_event_on_replay", False)
        and report.get("cleanup_verified", False)
    )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--create-and-delete-test-event", action="store_true")
    args = parser.parse_args()
    load_dotenv(ROOT / ".env")
    household = os.getenv("PETCARE_GOOGLE_CALENDAR_HOUSEHOLD_ID", "")
    try:
        provider = GoogleCalendar.for_household(household) if household else None
    except GoogleCalendarError as exc:
        report = {"passed": False, **error_details(exc)}
    else:
        report = (
            verify_calendar(provider, create_event=args.create_and_delete_test_event)
            if provider is not None
            else {"passed": False, "error": "calendar_not_configured"}
        )
    output = json.dumps(report, indent=2) + "\n"
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(output, encoding="utf-8")
    else:
        print(output, end="")
    return int(not report["passed"])


if __name__ == "__main__":
    raise SystemExit(main())
