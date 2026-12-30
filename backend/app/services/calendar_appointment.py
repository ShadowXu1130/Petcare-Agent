"""Simulated calendar events and portable calendar file generation."""

from datetime import datetime, timedelta, timezone
from typing import Any

CALENDAR_ACTION = "calendar_appointment"
CALENDAR_NAME = "PetCare 模拟日历"


def event_file(draft: dict[str, Any]) -> str:
    def utc_stamp(value: datetime) -> str:
        return value.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    def escape(value: str) -> str:
        return (
            value.replace("\\", "\\\\")
            .replace("\r\n", "\n")
            .replace("\r", "\n")
            .replace("\n", "\\n")
            .replace(";", "\\;")
            .replace(",", "\\,")
        )

    start = datetime.fromisoformat(draft["starts_at"])
    title = escape(draft["title"])
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//PetCare Agent//Demo Calendar//EN",
        "BEGIN:VEVENT",
        f"UID:{draft['event_id']}@petcare.local",
        f"DTSTAMP:{utc_stamp(datetime.fromisoformat(draft['created_at']))}",
        f"DTSTART:{utc_stamp(start)}",
        f"DTEND:{utc_stamp(start + timedelta(minutes=draft['duration_minutes']))}",
        f"SUMMARY:{title}",
    ]
    if draft["reminder_minutes"] is not None:
        lines.extend(
            [
                "BEGIN:VALARM",
                f"TRIGGER:-PT{draft['reminder_minutes']}M",
                "ACTION:DISPLAY",
                f"DESCRIPTION:{title}",
                "END:VALARM",
            ]
        )
    lines.extend(["END:VEVENT", "END:VCALENDAR"])
    folded = []
    for line in lines:
        segment = ""
        size = 0
        for character in line:
            width = len(character.encode("utf-8"))
            if size + width > 75:
                folded.append(segment)
                segment = " "
                size = 1
            segment += character
            size += width
        folded.append(segment)
    return "\r\n".join(folded) + "\r\n"
