"""Google Calendar adapter for one explicitly configured PetCare household."""

import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, build_opener

from backend.app.core.outbound import NoRedirect, bounded_json, endpoint_url
from backend.app.observability.traffic import dependency_attempt
from uuid import UUID


class GoogleCalendarError(Exception):
    pass


class CalendarContentsConflict(GoogleCalendarError):
    """An owned event no longer matches the approved appointment."""


class CalendarTimeConflict(GoogleCalendarError):
    """Google reported a busy window before a new event was submitted."""


@dataclass(frozen=True)
class GoogleCalendar:
    calendar_id: str
    name: str
    client_id: str
    client_secret: str
    refresh_token: str

    @classmethod
    def for_household(cls, household_id: str) -> "GoogleCalendar | None":
        prefix = "PETCARE_GOOGLE_CALENDAR_"
        if os.getenv(prefix + "HOUSEHOLD_ID") != household_id:
            return None
        values = [
            os.getenv(prefix + key, "").strip()
            for key in (
                "ID",
                "NAME",
                "CLIENT_ID",
                "CLIENT_SECRET",
                "REFRESH_TOKEN",
            )
        ]
        if not all(values) or values[0] == "primary":
            raise GoogleCalendarError("请配置专用 Google 日历和 OAuth 凭据。")
        return cls(*values)

    @staticmethod
    def _request(url: str, *, data=None, headers=None) -> dict:
        host = urlsplit(url).hostname
        if host not in {"www.googleapis.com", "oauth2.googleapis.com"}:
            raise GoogleCalendarError("Google Calendar endpoint is not allowed.")
        with dependency_attempt("calendar"):
            return bounded_json(
                Request(endpoint_url(url, host=host), data=data, headers=headers or {}),
                timeout=8,
            )

    def _collection(self) -> str:
        return (
            "https://www.googleapis.com/calendar/v3/calendars/"
            + quote(self.calendar_id, safe="")
            + "/events"
        )

    def _headers(self) -> dict[str, str]:
        token = self._request(
            "https://oauth2.googleapis.com/token",
            data=urlencode(
                {
                    "grant_type": "refresh_token",
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "refresh_token": self.refresh_token,
                }
            ).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )["access_token"]
        return {"Authorization": f"Bearer {token}"}

    def _find_event(self, event_id: str, headers: dict) -> dict | None:
        try:
            event = self._request(f"{self._collection()}/{event_id}", headers=headers)
            if not isinstance(event, dict):
                raise GoogleCalendarError("Google 日历返回了无效的预约数据。")
            return event
        except HTTPError as exc:
            if exc.code != 404:
                raise
            return None

    def reconcile_event(self, operation_id: str, draft: dict) -> dict | None:
        try:
            event = self._find_event(UUID(operation_id).hex, self._headers())
            return (
                self._verified_result(operation_id, event, draft=draft)
                if event
                else None
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise GoogleCalendarError("暂时无法核对 Google 日历预约。") from exc

    def cancel_event(self, operation_id: str, draft: dict | None = None) -> None:
        event_id = UUID(operation_id).hex
        try:
            headers = self._headers()
            try:
                event = self._find_event(event_id, headers)
            except HTTPError as exc:
                if exc.code == 410:
                    return
                raise
            if event is None or event.get("status") == "cancelled":
                return
            self._verified_result(operation_id, event, draft=draft)
            self._delete_event(f"{self._collection()}/{event_id}", headers)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise GoogleCalendarError("暂时无法取消 Google 日历预约。") from exc

    @staticmethod
    def _delete_event(url: str, headers: dict) -> None:
        request = Request(
            endpoint_url(url, host="www.googleapis.com"),
            headers=headers,
            method="DELETE",
        )
        with dependency_attempt("calendar"):
            try:
                with build_opener(NoRedirect()).open(request, timeout=8):
                    pass
            except HTTPError as exc:
                if exc.code not in {404, 410}:
                    raise

    @staticmethod
    def _verified_result(
        operation_id: str, event: dict, *, draft: dict | None = None
    ) -> dict:
        event_id = UUID(operation_id).hex
        if not isinstance(event, dict):
            raise GoogleCalendarError("Google 日历返回了无效的预约数据。")
        properties = event.get("extendedProperties")
        private = properties.get("private") if isinstance(properties, dict) else None
        if (
            event.get("id") != event_id
            or event.get("status") == "cancelled"
            or not isinstance(private, dict)
            or private.get("petcareOperationId") != operation_id
        ):
            raise GoogleCalendarError("Google 日历返回了不匹配的预约。")
        if draft is not None:
            start = datetime.fromisoformat(draft["starts_at"])
            end = start + timedelta(minutes=draft["duration_minutes"])
            reminder = draft["reminder_minutes"]
            overrides = (
                [] if reminder is None else [{"method": "popup", "minutes": reminder}]
            )
            actual_reminders = event.get("reminders")
            try:
                matches = (
                    event.get("summary") == draft["title"]
                    and datetime.fromisoformat(event["start"]["dateTime"]) == start
                    and datetime.fromisoformat(event["end"]["dateTime"]) == end
                    and isinstance(actual_reminders, dict)
                    and actual_reminders.get("useDefault") is False
                    and actual_reminders.get("overrides", []) == overrides
                )
            except (KeyError, TypeError, ValueError):
                matches = False
            if not matches:
                raise CalendarContentsConflict(
                    "Google 日历预约与审批内容不一致，请核对现有事件。"
                )
        link = event.get("htmlLink", "")
        parsed = urlsplit(link if isinstance(link, str) else "")
        if parsed.scheme != "https" or not (
            parsed.netloc == "calendar.google.com"
            or (parsed.netloc == "www.google.com" and parsed.path == "/calendar/event")
        ):
            raise GoogleCalendarError("Google 日历未返回有效的预约链接。")
        return {"event_id": event_id, "external_calendar_url": link}

    def create_event(self, operation_id: str, draft: dict) -> dict:
        event_id = UUID(operation_id).hex
        collection = self._collection()
        start = datetime.fromisoformat(draft["starts_at"])
        reminder = draft["reminder_minutes"]
        body = {
            "id": event_id,
            "summary": draft["title"],
            "start": {"dateTime": start.isoformat()},
            "end": {
                "dateTime": (
                    start + timedelta(minutes=draft["duration_minutes"])
                ).isoformat()
            },
            "reminders": {
                "useDefault": False,
                "overrides": []
                if reminder is None
                else [{"method": "popup", "minutes": reminder}],
            },
            "extendedProperties": {"private": {"petcareOperationId": operation_id}},
        }
        try:
            headers = self._headers()
            event = self._find_event(event_id, headers)
            if event is None:
                availability = self._request(
                    "https://www.googleapis.com/calendar/v3/freeBusy",
                    data=json.dumps(
                        {
                            "timeMin": start.isoformat(),
                            "timeMax": (
                                start + timedelta(minutes=draft["duration_minutes"])
                            ).isoformat(),
                            "items": [{"id": self.calendar_id}],
                        }
                    ).encode(),
                    headers={**headers, "Content-Type": "application/json"},
                )
                calendars = availability.get("calendars")
                window = (
                    calendars.get(self.calendar_id)
                    if isinstance(calendars, dict)
                    else None
                )
                if (
                    not isinstance(window, dict)
                    or window.get("errors")
                    or not isinstance(window.get("busy"), list)
                ):
                    raise GoogleCalendarError("无法核实所选时段是否空闲，请稍后重试。")
                busy = window["busy"]
                if busy:
                    raise CalendarTimeConflict(
                        "所选时间与目标日历中的现有安排冲突，请更换时间后重新确认。"
                    )
                try:
                    event = self._request(
                        collection,
                        data=json.dumps(body).encode(),
                        headers={**headers, "Content-Type": "application/json"},
                    )
                except HTTPError as exc:
                    if exc.code != 409:
                        raise
                    event = self._request(f"{collection}/{event_id}", headers=headers)
            return self._verified_result(operation_id, event, draft=draft)
        except (URLError, TimeoutError, ValueError, KeyError) as exc:
            raise GoogleCalendarError(
                "Google 日历暂时无法确认预约，请检查授权后重试。"
            ) from exc
